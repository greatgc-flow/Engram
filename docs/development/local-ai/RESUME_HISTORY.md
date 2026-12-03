Archived from RESUME_HANDOFF.md on 2026-12-03.

# Engram implementation handoff

## Baseline

The immutable Rev. 0.6 package is at `c59c0e42bb6584bc873269b7128a1c94ecba3229`. The SHA-256 manifest audit verified eight listed files, 150 acceptance cases, 50 ADRs, 28 risks and nine requirement groups. Keep acceptance execution evidence in development records. Engram main was observed at `61076a4734d691fe917bee562a2e2bec9c7a9148` and PeerHub main at `b1d877d689a9bc79d16054de7371b28b108049fd`. Review and merge ownership is independent of these receipts.

The Windows hosted runner verifies portable runtime and synthetic service behavior. It does not qualify a production GPU workload. [Accelerator profiles](ACCELERATOR_PROFILES.md) qualify devices and backends by measured capacity, placement, context and quality on the target host. The RTX 3060 is one reference configuration.

## Native evidence and scope

| Work | Observed scope | GitHub |
| --- | --- | --- |
| WP3 / T70–T71 | Exact locked application venv reconstruction with the source absolute path unavailable. Different Windows volumes, Unicode paths, native extension, regenerated pip launcher, missing-wheel refusal, preserved project pin and registry. | [#156](https://github.com/greatgc-flow/Engram/pull/156), [#157](https://github.com/greatgc-flow/Engram/pull/157) |
| WP3 / T72 subset | Read-only reference diagnostics for registered environments, consumer bindings, project pin, active series and pending operations. Live processes, external projects and backups remain unknown. | [#158](https://github.com/greatgc-flow/Engram/pull/158), [CI](https://github.com/greatgc-flow/Engram/actions/runs/46131706052/job/140938083784) |
| WP0 / POC-05 / T13 subset | EDB PostgreSQL 17.12 and pgvector 0.8.7 on a restricted Windows token. Exact artifacts, local listener, limited database role, vector order, restart, separate-cluster logical restore and unchanged service inventory. | [#159](https://github.com/greatgc-flow/Engram/pull/159), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46132505104/job/140940544080) |
| WP3 / T69 subset | Extra-Python component through the existing Engram update verb. RED observed parser rejection. GREEN verified preview equivalence, isolation from unrelated discovery and invalid-scope refusal. Windows CI passed 2,624 tests and 154 subtests. The real 3.14.8 to 3.14.10 patch preserved the exact pin. | [#160](https://github.com/greatgc-flow/Engram/pull/160), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46132633190/job/140940950754) |
| WP0 / POC-03 / T75 subset | Windows x64 Hindsight slim 1.3.0, 186 exact wheels and 394,808,232 compressed bytes. The restricted Windows token passed offline pip, four native imports and the help entrypoint. The closure includes required vendor SDKs. | [#161](https://github.com/greatgc-flow/Engram/pull/161), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46133472729/job/140943537909) |
| WP3 / T71 metadata | Byte-exact Python registry and referenced locks through scoped backup and restore. The native job restored missing metadata on a second Windows volume and rebuilt the locked app environment. Same identity, conflict refusal and journal recovery passed. | [#162](https://github.com/greatgc-flow/Engram/pull/162), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46143926894/job/140975706616) |
| WP3 / T72 live reference | Opt-in exact executable observation with partial coverage. A real retained 3.14.8 process protected its build while 3.14.10 was active. Two states were observed before and after child exit. Unseen processes and external reference completeness remain unresolved. | [#163](https://github.com/greatgc-flow/Engram/pull/163), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46143470926/job/140974316170) |
| WP3 / T71 offline artifacts | Scoped opt-in pack restored the exact interpreter archive and wheel caches and reconstructed the interpreter and native venv on a different Windows volume. | [#164](https://github.com/greatgc-flow/Engram/pull/164), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46151045848/job/140997543721) |
| WP3 / T72 backup reference | Explicit same-installation backup observation protects retained builds using bounded metadata. A retained 3.14.8 build stayed protected by an explicit backup after its process exited. The combined Windows suite passed 2,645 tests and 154 subtests. | [#165](https://github.com/greatgc-flow/Engram/pull/165), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46151235477/job/140998113997) |
| WP3 / T67 compatible app patch | Opted-in app creates a new immutable generation from the exact wheel set. Native CPython 3.14.8 to 3.14.10 passed. Candidate import failure rolled back, then the successful retry preserved the previous app generation. | [#166](https://github.com/greatgc-flow/Engram/pull/166), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46210996620/job/141184448022) |
| WP3 / T71 replacement adoption | An explicit operation adopts validated Python runtime metadata and cache into a different provisioned installation ID. The replacement Windows volume rebuilt CPython and its locked native venv; it retained the replacement ID and original artifact and dependency identities. Conflicting destinations remain protected. | [#167](https://github.com/greatgc-flow/Engram/pull/167), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46211208948/job/141185104783) |
| WP3 / packaging | Portable ZIP inputs exclude installed extra interpreters, managed venvs and the reserved AI tree. A synthetic archive and its embedded hash manifest passed the exclusion check. The combined Windows job passed 2,656 tests and 154 subtests. | [#168](https://github.com/greatgc-flow/Engram/pull/168), [Windows job](https://github.com/greatgc-flow/Engram/actions/runs/46211455420/job/141185904329) |

## PeerHub upstream contract check

The separately maintained PeerHub candidate `d1a59383c8f668a7f65585d08b4d29f33c2e2251` passed 42 synthetic activity export, limits, receipts, consumer replay and recovery tests on Linux. Its activity contract version is `peerhub.activity/1.0`. Use explicit `--db` and per-stream scope, keep the record, evidence and outcome channels distinct, preserve lineage, and commit checkpoint and accepted or quarantined events together. The projection omits prompt and response text. Engram deployment of this producer remains open. The compatibility fallback remains the existing approved closed-snapshot reader. Live SQLite readers can materialize WAL/SHM sidecars.

[PeerHub branch contract](https://github.com/greatgc-flow/peerhub/blob/d1a59383c8f668a7f65585d08b4d29f33c2e2251/docs/implementation/activity/CONTRACT.md) · [Synthetic exchange](https://github.com/greatgc-flow/peerhub/blob/d1a59383c8f668a7f65585d08b4d29f33c2e2251/docs/implementation/activity/engram-v1.json).

## Hermes upstream contract check

Closed 2026-12-03 with the Rev. 0.6 plan (BL-06).

Hermes v0.23.4 resolves to commit `8fc0374447313e276f6b9a2764bfc750190c966a`. Its developer environment builder exposes `--python` for the build target and first resolves the vendor toolchain, including the vendor-pinned Python. The standard Windows bootstrap publishes the launcher through a persisted user PATH write. That route fails the portable footprint requirement. The Engram decision remains open until a supported launcher and update flow is shown with an external interpreter or the owner approves an isolated vendor-private footprint. No native Hermes installation was run.

[Explicit developer build argument](https://github.com/NousResearch/hermes-agent/blob/8fc0374447313e276f6b9a2764bfc750190c966a/pm/build_env.py#L37-L58) · [Tool resolution](https://github.com/NousResearch/hermes-agent/blob/8fc0374447313e276f6b9a2764bfc750190c966a/pm/environment.py#L279-L303) · [Windows launcher publication](https://github.com/NousResearch/hermes-agent/blob/8fc0374447313e276f6b9a2764bfc750190c966a/scripts/install.ps1#L1429-L1478).

## Cross-validation of backup and process observation

Both feature branches were combined locally for targeted validation.
The 214 tests passed, with one Windows-specific long-path assertion
deselected on Linux. A packaging fixture included the static runtime
backup module and excluded the synthetic registry, dependencies lock,
backup ZIP and personal data. A synchronized pair of Linux exporters
published one complete ZIP and preserved the winning file. Rev. 0.6's eight manifest entries and
package tree remain byte-exact.

The combined patch, recovery and packaging branches passed 236 focused Linux
tests and eight selected help assertions. The Linux selection deselected
the Windows-specific extended path assertion. A synchronized Linux
test exercised an overlapping rebind apply while the candidate probe
was running and verified that only the first operation published.
The original design package
is byte-exact. Windows CI supplies the native interpreter, relocation, and
replacement identity evidence separately.

## Remaining dependencies

Closed 2026-12-03. Engram core and signed optional packs supersede the Rev. 0.6 plan (BL-06).

| WP | Status and next gate |
| --- | --- |
| WP0 | **PARTIAL.** Run native Hermes manager footprint and external-interpreter or vendor-private contract. Qualify Hindsight against the verified PostgreSQL pair with explicit local providers and independently verify Knowledge Bank source locators. Measure CPU/GPU context and resource behavior on the intended target configurations. |
| WP1–WP2 | **IMPLEMENTED IN FEATURE BRANCHES.** Registry, provider, selection, child execution, extra install and exact project pins have scoped evidence. Recheck installation and shipped manifests at final integration. |
| WP3 | **PARTIAL.** Coordinated app restart and post-commit application rollback, bare update and detached coordinator participation, coordinated application-data restore, authoritative retirement coverage, and T73 uninstall integration remain open. Keep unresolved references protected. |
| WP4 | **NOT_RUN.** After applicable runtime lifecycle gates, start with legacy/collision/absent-AI invariants, static wrapper packaging, explicit setup plan and shared-lock refusal. AI profiles require their own verified artifact and process contracts. |
| WP5 | **NOT_RUN.** Verify native vendor bindings, local model and separate Memory/Knowledge Bank generations under exact provider and synthetic data fixtures. |
| WP6 / WP6b | **NOT_RUN for Engram integration.** Reuse the installed PeerHub CLI with a selected store and per-stream enrollment. The native-stream fallback has bounded coverage. Feature-branch Activity Export needs an enabled, versioned producer and consumer replay, conflict and restore tests before treating it as integrated. |
| WP7 | **NOT_RUN.** Scope enrollment and ledger idempotency precede source adapters, verified provenance and bank promotion. Use synthetic records. |
| WP8 | **NOT_RUN.** Context capacity, compute admission, sleep fencing and skill promotion depend on measured local profiles and the evidence layer. |
| WP9 | **NOT_RUN.** Cross-store restore, effective egress and write containment, reproducible release and quality-aware token evaluation still need their integration gates. |
| WP10 | **NOT_RUN.** Optional scope follows the measured need and the relevant security and quality gates. |

Use the frozen catalog for ownership and expected outcomes. Keep fixture receipts scoped to their executed assertions. A test on a synthetic service or disposable data directory does not establish behavior on the user's existing local installation.

## 2026-11-29 follow-up checkpoint

- The interrupted integration is [draft #175](https://github.com/greatgc-flow/Engram/pull/175), at `70eb4c7406f0a4d03ce7dd038fac57094f40adfc`. The journal compatibility correction passed [full Windows CI](https://github.com/greatgc-flow/Engram/actions/runs/46258512986/job/141332582982) with 2,828 tests and 173 subtests passing and three skips. The [Windows Python provider proof](https://github.com/greatgc-flow/Engram/actions/runs/46258512993) also passed. Keep #147 and #171 independently reviewable.
- The next working branch is `feat/default-managed-pack-update` from that exact integration head. Unscoped update includes managed application state in its report and supports the `--without-pack` opt-out. Existing `--only packages` remains Python-only. A known pack marker without a trusted catalog makes `--check` report an incomplete check. Production apply stays gated.
- The offline fixture runs an approved batch using the existing per-package journal. It updates signed AI, ContentFlow and Gamma with unchanged shared registry bytes. An altered approval is refused before writes. A failed second patch retains the earlier receipt and leaves the third patch unattempted.
- Reproduce the latest local checks with `python -m pytest -q _sys/tests/unit/test_default_pack_update.py _sys/tests/unit/test_pack_signed_release.py _sys/tests/unit/test_cli_help_contract.py::test_cli_reference_embeds_every_help_file_verbatim`. Linux passed 22 cases with the native Windows uninstall test skipped. Obtain separate Windows CI for the follow-up commit.
- The ContentFlow source layout decision lives on `design/colocated-ai-pack` in the ContentFlow repository. The existing ContentFlow build root and future `packs/ai/` have independent package IDs and release units. Actual AI runtime source, production catalog and trusted signer, exact public apply and recovery evidence remain open. The existing portable `AI` slot retains its identity.

The [first follow-up Windows run](https://github.com/greatgc-flow/Engram/actions/runs/46266993504/job/141359065276) reported three static help failures. The corrected follow-up wraps the usage at 80 columns and declares the pack opt-out under Options, with verbatim CLI reference coverage. The first run passed 2,830 other tests. The provider proof on that head passed.

The [second follow-up Windows run](https://github.com/greatgc-flow/Engram/actions/runs/46267525511/job/141360754050) passed the three earlier failures and found one further requirement. Each option must state its default in the Options table. The pack opt-out now states that its default is off. The native provider proof passed on both earlier heads.

## Local AI and ContentFlow component ownership

The [component integration draft](https://github.com/greatgc-flow/ContentFlow/pull/4)
contains the working package map and handoff. Build the `ai` and `contentflow`
artifacts independently from that repository. Keep the existing slot identities
and use the descriptor-based host coordinator for either package and future
packages from other repositories.

- Develop general-purpose local inference, agent adapters, memory, retrieval,
  embeddings and AI vendor integration in `packs/ai/`. The Hindsight native
  dependency smoke and its byte-exact 186-wheel lock have working source there.
  [Engram #161](https://github.com/greatgc-flow/Engram/pull/161) remains the
  historical host and vendor feasibility receipt.
- Develop OCR, transcription, speech synthesis, media assembly, QC and content
  review in ContentFlow. Its standalone CLI uses local tools and supports
  execution without the AI package. MarkItDown GC remains the source of native
  document inspection.
- Retain portable Python, package lifecycle, physical device observation and
  shared admission in Engram. The owning package handles model configuration
  and workload qualification. Hindsight and PostgreSQL/pgvector are user-installed
  with guidance only. Users provision their database service.
- The existing `engram media` command remains an inventory and exception report
  for installed users. Follow the ContentFlow entry points for media execution.
  Production catalog and signed apply are open in [#176](https://github.com/greatgc-flow/Engram/pull/176).
  Its exact [follow-up Windows CI](https://github.com/greatgc-flow/Engram/actions/runs/46268013496/job/141364415302)
  passed 2,833 tests, 173 subtests and the native Python transfer receipts.

## Cross-package CLI review

The Engram overview still lists all 16 public verbs. Its workflows use
individual Windows CMD invocations and distinguish local reports, package
update scope and standalone application commands. `engram python ACTION
--help` prints static help before setup. Python arguments after `--` still
go directly to the child, including `--help`. The command reference includes
the Python group entry and examples for both paths.

ContentFlow and the AI pack have independent application entry points. Review
their updated command summaries and compatibility forms in the ContentFlow
CLI review branch. Engram's public verbs and managed package selectors keep
their existing spellings. Use the paired draft receipts for exact native
verification.

## Signed pack catalog checkpoint

Branch `test/signed-pack-catalog` verifies a separate signed, approved
`TEST_ONLY` catalog before the existing offline update planner receives
candidates. One synthetic ContentFlow patch exercises the existing exact
approval and journal with AI retained and the third package absent.
See [catalog proof](../optional-pack/E4_SIGNED_FIXTURE.md#signed-update-catalog-fixture).

The production catalog needs its approved signer, release manifests and
trusted update, expiry and revocation sources. The fixture has no route
from the public `engram update` command. Production signing keys and release
assets are neither provisioned nor distributed by this checkpoint.

## Public catalog preflight checkpoint

Branch `feat/pack-update-catalog-preflight` connects unscoped
`engram update` to verification of core-shipped catalog metadata.
The production and fixture signature domains are distinct and share
the pinned Ed25519 verifier. Catalog absence or refusal remains visible
as incomplete, including after confirmed tool updates. The public path
executes no pack and does not read the existing registry marker's bytes.
See the [shipped inputs and gates](../optional-pack/E4_SIGNED_FIXTURE.md#shipped-catalog-preflight).

The next increment needs the reviewed production signer and input files,
the authoritative installed generation reader, and the production
registry-to-journal patch transaction. Use the exact ContentFlow and AI
package builds from [ContentFlow #11](https://github.com/greatgc-flow/ContentFlow/pull/11)
as independent verification inputs. Do not substitute the test publisher
or toolchain for released assets.

## Installed pack and portability checkpoint

Branch `feat/pack-installed-update-preview` connects the verified
catalog to read-only package comparison. It tests owned and unchanged
programs, same-minor patch candidates, migration-bound releases,
retained data, a missing third pack, changed files and incomplete
lifecycle journals. The output is advisory until the production release
admission and patch transaction are connected.

See the [portability matrix](PORTABLE_HOST_REQUIREMENTS.md) for local
components, separately staged provider assets, and OS-level prerequisites.

## Public pack apply and recovery checkpoint (2026-11-30)

Branch `feat/pack-signed-update-apply`, [draft #182](https://github.com/greatgc-flow/Engram/pull/182),
continues #181 at `8e9fd410`. A confirmed unscoped `engram update`
applies verified same-minor pack patches and restores changed programs
from the offline release archive. Each pack runs in one
`pack-release-apply` journal under the lifecycle lock. An interrupted
pack journal is finished when every step completed and rolled back
otherwise, through `engram update` or `engram repair --resume/--rollback`.
The design review added verifier DLL pins, path-length and disk-space
checks before staging, and rename retries. See
[public pack apply and recovery](../optional-pack/E4_SIGNED_FIXTURE.md#public-pack-apply-and-recovery)
for the contract, open design points and the approval table.

- Local Windows 11 run of `_sys/tests/unit/test_default_pack_update.py`:
  14 passed. The full local suite had 2,849 passed, 9 skipped and one
  environment failure: the uv-created venv lacks `distlib` for
  `test_venv_repair.py::test_regenerate_console_scripts`.
- The [first Windows CI run](https://github.com/greatgc-flow/Engram/actions/runs/46399025909/job/141780342845)
  passed 2,855 tests and 173 subtests with 3 skips. One failure was a
  real path budget finding: under the runner's deep temp folder, the
  restore quarantine path needed 261 characters, and the MAX_PATH guard
  refused it. The quarantine folder is now `<slot>/app/quarantine/<op>`
  without the nested 68-character generation name.
- The [corrected Windows CI run](https://github.com/greatgc-flow/Engram/actions/runs/46400188519/job/141784339442)
  at `47e36d4` passed 2,856 tests and 173 subtests with 3 skips. The
  native provider proof also passed.
- Reproduce with `python -m pytest -q _sys/tests/unit/test_default_pack_update.py`
  using `requirements-dev.txt`. Git for Windows supplies the OpenSSL CLI
  used by the signing fixture.
- Next steps: approval of the production signer, verifier and release
  inputs; a production launcher and first-install transaction that
  select `app/generations`; per-publisher manifest signatures if the
  owner wants a second root; and a reclamation policy for superseded
  generations and quarantined programs.

## Code review and branch cleanup (2026-11-30)

A high-effort review of the #182 increment found nine issues, all fixed
with regression tests:

- Recovery that is already finished elsewhere reports `ALREADY_RECOVERED`.
- Journal identities must use the exact operation ID format and package
  and profile IDs, so a `..` segment cannot redirect a rollback.
- A failed pack journal returns the pack results before core and tool
  apply.
- Dangling links count as existing during quarantine.
- A damaged archive copy no longer hides a valid one in the next folder.
- A restore that leaves a patch pending asks for another run.
- The next-steps text mentions pack changes.
- Registry reconciliation accepts only the exact journal images.
- A stale candidate generation folder gets an actionable message.

Branch cleanup kept one open line per purpose. #182 is the single
integration PR into `main` (merged as `626a85c`). #148 is the dependabot
update. #161, which had absorbed #159, was closed after the merge. Its
Hindsight proof now lives in ContentFlow `packs/ai` with the
`ai-pack-qualification` workflow. The Windows PostgreSQL/pgvector probe
remains a historical receipt in the closed #161 and #159. Database
service provisioning is still an Engram responsibility, so restore that
branch if the work resumes.
`test/local-ai-wp0-windows` stays because [WP0](WP0.md) links to it. 33
draft PRs (#144–#147, #149–#160, #162–#171, #175–#181) were closed
because their commits or equivalent patches are in #182 or #161. Their
branches were deleted, along with three branches that had no PR. Each
closed PR keeps its page, CI receipts and a branch restore button.

## Two-peer cross-review (2026-11-30)

PeerHub batch `engram-cf-merge-review-20261130` sent one frozen packet
to cx.astra and ag.deepthink. The acceptance bar was that ContentFlow
and the Local AI pack work alone and together. Both voted AGREE with no
SAFETY blockers.

From ag's EDGE notes, a regression now covers a crash before the restore
quarantine rename: the original program stays in place, recovery rolls
back, and the next update restores it. A diverged registry error now
names the manual check and `engram repair --rollback`. The MAX_PATH
preflight counts pack member paths only; journal and registry paths
fail closed. Moved ContentFlow venvs still require the documented
rebuild.

Evidence that both packages work together: the portable probe installs
both wheels into one venv and runs all four commands (`together: PASS`).
Engram's `test_ai_and_contentflow_update_together_and_independently`
patches both packs in one update and then AI alone, leaving the
ContentFlow row and bytes unchanged.

## Pack production path checkpoint (2026-12-02)

Owner decisions: the catalog key is an offline, passphrase-encrypted
Ed25519 PKCS#8 file, signed by a local owner-run script and never in CI;
ContentFlow and AI archives are separate ContentFlow release assets; one
root of trust (no publisher signatures); the verifier is a static
OpenSSL 3.5.10 `openssl.exe` built from source in CI; ContentFlow and the
AI pack are MIT.

Merged to `main`:

- [#187](https://github.com/greatgc-flow/Engram/pull/187): portable ZIP
  keeps `_sys/defaults/packages` and `_sys/core/pack-verifier`;
  `tools/release/pack_catalog.py` (keygen, build, sign with self-verify);
  `pack-verifier.yml` (static build, artifact only). See
  [PACK_SIGNING.md](../optional-pack/PACK_SIGNING.md).
- [#188](https://github.com/greatgc-flow/Engram/pull/188):
  `engram pack list|install|remove`, first-install and removal journals,
  venv build on install, patch and restore, relocate rebuild (move and
  copy), `<root>\bin` shims on the Engram terminal PATH, download through
  a signed `source_url`, CPython 3.12.16 offline pin, and the user guide
  [packs_guide.md](../../packs_guide.md). Pre-merge review: three rounds
  (batches `pack-prod-merge-review-20261202`,
  `pack-prod-merge-recheck-20261202`, then a cc.effort recheck), final
  AGREE.

Still owner-gated, in order:

1. Generate the primary and standby keys (`pack_catalog.py keygen`).
2. Approve and place the verifier artifact in `_sys/core/pack-verifier/`.
3. Tag ContentFlow `contentflow-v0.1.0` and `ai-v0.1.0`, review the draft
   releases and publish them.
4. Build the catalog draft with the published digests and `source_url`
   values, sign it, and ship it in the next Engram core release.

Open: the Hindsight closure is not shipped (dependency-free AI wheel
only); running pack processes are not detected before removal; superseded
generations and quarantined programs have no reclamation policy yet.

## Agent context (moved from assistant memory, 2026-12-03)

- Owner request ledger and backlog for Engram and ContentFlow: [OWNER_REQUESTS.md](../OWNER_REQUESTS.md).

- Owner decisions (2026-12-03): MarkItDown GC, PeerHub, faster-whisper, the Hindsight dependency closure and similar pip packages get manual install guidance only. Hindsight and PostgreSQL/pgvector are outside Engram and AI pack management, including database provisioning (BL-03).
- v3.13.0 shipped 2026-12-03 (tag on 3802640; all tag gates passed: CI, build-candidate, winget-smoke, clean-room-hosted, upgrade-gate, promotion; clean-room-sandbox skipped as a self-hosted job). Ships signed catalog sequence 2 (ContentFlow Lite 0.2.0 + AI Lite 0.1.0, historical ContentFlow 0.1.0 manifest), the Python prerequisite preview and the `--verify-only` 0.1 to 0.2 migration. Design: [TRAIN_v3.13.0_DESIGN.md](../optional-pack/TRAIN_v3.13.0_DESIGN.md); host evidence in #192. Key backup (REL-3): a verified same-disk copy of both keys exists (2026-12-03); an off-disk copy with separately recoverable passphrases is still recommended (owner). The design's Backlog EDGE items are closed (2026-12-03, branch `docs/edge-backlog-notes`): the staging leftover, the no-return-to-0.1.0 after `pack remove`, and the unpinned `link` tools on PATH are documented in `packs_guide.md` and ContentFlow `INSTALL.md`. CF-1 timings stay under the 2 s `path` threshold (see the ContentFlow handoff), so no change. No WinGet upstream submission.
- v3.13.1 shipped 2026-12-03 (#195, tag on ad8d9dd; all tag gates passed, clean-room-sandbox skipped). Signed catalog sequence 3 pins ContentFlow Lite 0.2.1 and AI Lite 0.1.0 and keeps historical manifests for installed ContentFlow 0.1.0 and 0.2.0 (0.2.0 to 0.2.1 is a compatible patch). It also ships Node.js 26.14.0, VS Code 1.149.0 and the #193 pip pins. No WinGet manifest copy, as for 3.13.0 (channel paused). The signing keys and `.pass.dpapi` files are in the workspace `engram-keys` folder, not `%LOCALAPPDATA%\EngramSigning`; set `$keyDir` to it. The auto-mode classifier blocks agent-run signing, so the owner runs the DPAPI sign script.
- v3.13.2 shipped 2026-12-03 (#197, tag on dc672ed; CI, build-candidate, clean-room-hosted, upgrade-gate, winget-smoke and promotion passed, clean-room-sandbox skipped; published 10:34:34 UTC with 5 assets; post-release closure passed). Ships #196: default `engram update` patches registered extra Python series (BL-07). Timeline: #196 opened 09:38, release published 10:34 (56 min; three 13-minute CI cycles on the same content and 300 s watcher polling), see `docs/development/RELEASE_PIPELINE_SPEED.md` on branch `perf/release-pipeline`. Local install: plain `engram update -y` kept 3.13.1 because core discovery was cached; `engram update -y --refresh --only engram` staged 3.13.2. Branch cleanup: merged or superseded remote branches deleted; `test/local-ai-wp0-windows` stays (WP0 link).
- The Rev. 0.6 plan (WP0-WP10, including Hermes) is closed (BL-06). Verify remaining Windows portability cases on demand when a field report shows a failure (BL-02 folded into BL-04). BL-01 and BL-04 remain open.
- Production key custody decision currently permits encrypted PKCS#8 keys and DPAPI-protected passphrases in a per-user folder outside checkouts, with an offline backup recommended. The earlier decision required offline-only custody; follow the newer owner-approved procedure in [PACK_SIGNING.md](../optional-pack/PACK_SIGNING.md). Never put keys or passphrases in Git or CI.
- ContentFlow and AI releases are separate GitHub release assets; Engram catalog is their single root of trust, with no publisher signatures. Verifier is static OpenSSL 3.5.10. Both packs are MIT licensed.
- `pack_catalog.py sign` accepts a passphrase environment variable via `--passin-env`; use the DPAPI recipe in PACK_SIGNING.md, which removes the variable afterward. Do not use the old recipe that expects an interactive passphrase prompt.
- Local suite quirk: an uv-created development venv may lack `distlib`, failing only `test_venv_repair.py::test_regenerate_console_scripts`; embedded host Python also lacks `venv`, so use a uv CPython 3.14 scratch venv with `requirements-dev.txt` when needed. ContentFlow's audit rejects CRLF checkouts; use LF sources for packaged archive digest comparisons.
- Peer capacity is not guaranteed: the 2026-12-02 design review had only one available non-rest seat and other tiers exhausted. Review/merge and release gates remain owner decisions; do not infer approval from green CI.
- The owner-requested use-case install guide is [ContentFlow INSTALL](https://github.com/greatgc-flow/ContentFlow/blob/main/docs/INSTALL.md) with the [Engram packs guide](../../packs_guide.md). A 2026-12-03 audit found standalone, managed, both packs, update and remove covered; it added offline managed-tool install. `engram update --offline` skips pack downloads only; core and tool discovery can still go online. Owner decision (2026-12-03): keep this as a documented caveat, no code change.
