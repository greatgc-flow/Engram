# Execution sequence and migration decision

**Pilot in progress. No publication, archive or deletion authorized.** See [current source decisions](#source-decisions-on-december-29). See the [implementation and remaining gates](README.md#traceability). The target quality score covers design readiness only.

## 1. Work order

Each work item begins with one failing test against a synthetic fixture, adds the smallest implementation to turn it green, then refactors and replays all prior tests. Keep English code and docs, a non-main branch and a single integrator for shared definitions. The ranges below are exact acceptance IDs, with detailed Given/When/Then in acceptance.csv. Unit tests use injected facts, filesystem, network, clock and process doubles. Native evidence is separate.

| Work | Depends on | First red → deliverable | Exit evidence | Effort* |
|---|---|---|---|---|
| W0 · baseline | — | T001 → read sources and freeze IDs and legacy kit expansion | T001–007, all rows accounted for and effective override diff | 1–2 d |
| W1 · resolver | W0 | T008 then T013 → normalized variants, pure choice graph and reasons | T008–027, deterministic plan bytes, cycle and incompatibility diagnostics | 2–4 d |
| W2 · selectable preview | W1 | T028 → TUI, plain mode, JSON and approval identity | T028–035, golden transcripts at narrow and Korean widths, stale-plan refusal | 2–3 d |
| W3 · portable | W1 | T036 → existing adapters, minimal setup, file transaction and rollback | T036–052, relocation and recovery simulation, no existing-command regression | 5–8 d |
| W4 · host delivery | W1 | T053 → stage-only cache, separate interactive assist and offline enforcement | T053–066, fake installer receipts, cancelled and reboot paths, network-denied run | 2–4 d |
| W5 · product sets | W2, W3, W4 | T067 → packs, media, local AI, optional Office and manual guides | T067–084, independent and combined pack smoke, profile diagnostics | 4–7 d |
| W6 · cutover rehearsal | W5 | T085 then T090 → move, recovery and bridge release fixtures | T085–096, Windows matrix, restore proof and legacy compatibility report | 3–6 d |
| W7 · first move | W6 component evidence | T097 → independent distribution and user procedure | T097–104, separated by release and source | See below |

*W0–W6 planning assumption, one experienced developer, eight-hour days. Serial 19–34 engineering days. With three available workstreams after W1 the longest dependency path is W0 → W1 → W3 → W5 → W6, about 15–27 working days excluding integration overhead, product qualification queues, signing, approvals and waiting for older clients. Estimates are not commitments. Ship internal previews at W2 and a file-only pilot after W2+W3, without waiting for repository retirement. If W4 is blocked, keep affected rows GUIDE_ONLY and continue offline pilot testing. Re-estimate after W1 and W3.

### RED entry contract

Create a scoped checkout of the latest descendant of the pinned Engram commit. Compare all source heads first. Stop only the affected import on divergence. Inspect current development rules and the applicable release gates. Keep private source material outside public Git, including fixtures and CI logs. Use synthetic IDs for private cases. Run the [focused app checks](README.md#reproduce-the-checks). On the Engram test interpreter use an isolated full Python with repository dev requirements. The historical handoff recommends serial tests. Do not use the embedded interpreter as a general test venv.

The initial test location is `_sys/tests/unit/test_apps_inventory.py` alongside the existing test_pack_first_install.py and test_provisioner_autoinstall.py. First assertion against the proposed function `apps_catalog.normalize(sources)` expects one effective ID for duplicate identical payloads and both provenance references. Then assert 61 → 52 on the public snapshot, T002 unknown entry, T003 override drift and the six identical vs three different pairs. Run the focused test, record the intended assertion failure after imports resolve, then implement only normalization. No new dependency or installer during W0. Keep private counts and source identities out of public tests unless independently approved. Advance only with actual results.

**Contract fixtures.** plan.schema.json describes an unsigned body. fixture-archive.json models two tiny already cached synthetic inputs, not the size of real 7-Zip. fixture-handoff.json leaves a missing-digest MSI as guidance. Their hashes are dummy identities. Use a separate envelope containing the canonical body hash and approval, never derived from display text. Validate the schema first, then verify references, uniqueness by ID, chosen group membership, effective pin match, dependency order, status consistency, host policy and readiness under lock. A syntactically valid fixture grants no authority.

**Results.** Return a summary plus per-action {id, owner, code, before_ref, after_ref, evidence_ref, next_action, retryable}. Installed requires verified identity and owner receipt. Feature ready also requires all probes and inputs. Do not log full paths, raw environment, private endpoints or prompts. Record build, OS, architecture, test ID, fixture digest, before/after evidence and duration. Results are PASS, FAIL, BLOCKED or NOT_RUN. A model's review is never a signature.

### Windows qualification

| Environment | Required evidence |
|---|---|
| Fresh Windows 11 x64 standard user, second supported Windows image where claimed | Pre-bootstrap cancel, minimal bootstrap, CLI and TUI, no global effects or extra downloads, retry idempotence |
| Moved local volume, Korean path with spaces, long paths disabled, read-only media, low capacity | Identity check, no drive-letter dependence, explain length failure before writes, portable data retained and system bindings invalidated |
| Network disabled before launch, valid and stale cache | No DNS/HTTP from offline actions, complete misses, expiry rejection, missing helper refusal |
| Running process, power cut after each journal phase, concurrent legacy updater, copied root | No dual owner, verified previous generation or resumable pending state, repeat recovery twice |
| Disposable VM with test MSI and EXE plus manual desktop | Explicit consent, decline, restart, wrong signer, false success, system update and no automatic uninstall |
| CPU-only, optional RTX 3060-class GPU, missing runtime DLLs, existing services | CPU path unaffected, prove actual local inference and device placement separately. Test Office formats only with matching licensed apps. |
| Legacy Engram, standalone ContentFlow, PortaKit tree, combined pack pair | Repeat install, check, update, rollback, import and remove. Compare canaries, plugin preservation, tool-path contract, data and aliases. |

For footprint certification compare scoped pre/post observations for install, run, update, move, rollback and removal. Include profile, local app data, user environment, registry integration, services, tasks, startup and app-controlled caches. Record only redacted attributable differences. Unknown attribution or unobservable areas remain unverified. Do not equate a clean install with a clean launch. Proposed performance budget on a declared reference machine is P95 <500 ms for a warm cached plan over 52 public items and <100 ms for a local filter after load over 30 runs. Network and active probes must be explicit and cancellable. On Linux CPython 3.12.16 with a loaded catalog and empty install state, 30 warm offline runs over all 52 IDs measured P95 1.59 ms for observation and resolution and 0.07 ms for picker entry, editor filtering and exit with in-memory output. Windows reference timings remain NOT_RUN.

## 2. Source migration and exit gates

| Source and proposed destination in Engram | Preserve | Critical gate |
|---|---|---|
| PortaKit → defaults/apps, optional tools/aegis, legacy CLI compatibility | All 20 tools, two plugin pins, aliases and kits, plugin/offline support, provenance, Aegis source and assets, settings, docs and tests | The pilot now uses verified Aegis bytes at Engram commit 2df999bd. Complete source build recovery and released-client migration. Capture open issues #25, #27 and #36 with comments, evidence and disposition. Research tools remain candidates. |
| ContentFlow → packs/contentflow and packs/ai | Separate versions, CLI entry points, owners, standalone wheel builds, source contracts, 14 tool IDs, tests, locks, release workflows, SBOMs and data compatibility | Both currently signed Lite source URLs depend on ContentFlow. The compatible validator is in this branch. Use the reinstall decision below. |
| Operator overlays | Private pins, locks and test history | Local review only. No public export. |
| Engram → existing runtime/tool, Python and pack owners | Existing commands, update policy, repair and root layout, signed channel and privacy policy | No second writable manifest or bypass of current release gates. Recheck all live heads, downstream references and approvals before cutover. |

### Reinstall-first transition

Proposed on 2026-12-20 for the first standalone-to-Engram move. Keep the [user procedure](README.md#moving-from-a-standalone-installation) short. Do not require an in-place upgrade of every legacy version or reproduce the old GUI. Preserve existing tests and rescue paths. Continue routine Engram updates after the move.

**Release choice.** Prefer one integrated distribution containing the compatible validator and a newly signed catalog pointing to Engram. This can skip a separate bridge client only if older clients cannot consume incompatible metadata and all supported users have a tested independent reinstall or rescue path. Confirm the distribution channel and support commitments before choosing. Otherwise use the staged bridge in step 2. Neither route changes historical catalogs or authorizes publication.

**Execution plan for W7.** Start with the first failed precondition. The baseline catalog at 7276579 still points both Lite payloads at the original repository. A production candidate has not been evaluated. These eight [acceptance cases](acceptance.csv) remain separate from W0–W6.

| Order and dependency | Responsible role and work | Exit evidence | Estimated effort |
|---|---|---|---|
| A · T097 first | Release maintainer inventories required downloads, bootstrap inputs, update channel and legacy readers. Prepare the distribution and guide through the existing release process. | Candidate identity, origin list and channel compatibility result. Stop if either pack still requires a retiring source. | 0.5–1 day |
| B · T098–T099 after A | Windows tester uses two isolated clean environments, one with original remotes blocked and one disconnected. Include missing-media recovery. | Verified input and output hashes, clean root, network observations and actual launches. | 1–2 days |
| C · T100 alongside B | App maintainer rehearses fresh selection and optional import with disposable copies. | Compare original bytes, preferences, plugin choices and a real conversion after restart. | 0.5–1 day |
| D · T101 independently | Private operator tests export and restore on a second authorized host. | Retain results locally. An unresolved private restore blocks the affected source only. | 1–2 days |
| E · T102–T103 after relevant B–D checks for field use | Operator switches test callers, updates and rehearses a failed launch after a user edit. | Verified paths, sample results and proof that both old and newly edited data survive. | 0.5–1 day |
| F · T104 after release approval and actual distribution | Release owner tests rescue from the independent guide and reconciles each source with support and downstream records. Start history preservation during A. | Independent per-source review using the existing packet. Keep unresolved sources on hold. | 0.5–1 day plus the communicated support window |

Estimates cover hands-on rehearsal with a working candidate, available hosts and reviewed inputs. Exclude engineering fixes, signing, external approvals, evidence collection from users and elapsed support time. A → B → E → F drives the public sequence if C is ready. D joins E only for affected deployments. Release approval, archive and deletion remain distinct decisions.

**Evidence rules.** Use one record per case, candidate and relevant source. Record the build digest, environment, input state, observed result and retained evidence reference. Omit sensitive details from public reports. Use NOT_RUN until the scenario is exercised, FAIL for an observed mismatch and PASS only for the stated scope. Recheck affected results when payloads or the release channel change. A CI run on the repository does not promote any W7 case by itself.

Apply T090–T096 unchanged. An instruction to reinstall alone cannot satisfy the released_clients gate. Keep the old service available during the support window. A remaining caller with no tested alternative blocks retirement of that source. No fixed waiting period proves readiness.

#### Reader compatibility rehearsal

The [Windows recovery script](../../../tools/feasibility/windows_pack_recovery.py) needs full Git history. It restores the 3.13.2 catalog reader and PowerShell helper from dc672ed2, checks their Windows file hashes against the release manifest and uses a disposable root containing both installed Lite packs. The released reader must verify signed sequence 3 and reject each proposed URL. The helper stages only the compatible reader and synthetic version metadata. The registry, signed catalog, signature and trust file must remain byte-identical. The replacement reader must verify the same catalog and accept both proposed URLs. The following launch checks run after media removal.

The synthetic version only exercises the helper's version ordering. The test uses the current core dependencies and never installs the unsigned draft. It ends before channel delivery. For T097, check the actual fresh distribution and updater separately, including which catalog an older installation receives. Confirm both signed payloads and bootstrap downloads without the original repository. Keep retirement on hold until that evidence and the user recovery route are available.

#### Legacy rescue rehearsal

The [Windows run at 1011e83](https://github.com/greatgc-flow/Engram/actions/runs/50630994417/job/156229506891) exercised the [3.13.2 recovery guide](README.md#recover-missing-zips-on-engram-3132). The released pack installer accepts an explicit local ZIP but rejects the pilot's `--offline` option. The test used the launcher, dispatcher, pack modules and signed defaults from dc672ed2 with a separately prepared Python runtime. It started without a pack registry or cached artifacts. The public Engram recovery export supplied both ZIPs. Both verification commands completed before any installation. The registry and artifact cache remained absent until installation.

The original launcher listed ContentFlow Lite 0.2.1 and AI Lite 0.1.0 as installed. After detaching the media, the generated commands ran a sample brief and the AI version check. This covers absent packs with a working Python prerequisite. The checkout supplies the export, which is absent from the released client. T104 remains NOT_RUN pending a distributed rescue route and reconciliation of support records. No machine-wide network isolation or production download was tested.

#### Standalone rescue kit on 2026-12-21

The [Windows run at 010aa34](https://github.com/greatgc-flow/Engram/actions/runs/50733420661/job/156552312471) installed both missing packs from the [standalone kit](README.md#prepare-rescue-media-from-source) through the 3.13.2 launcher. Both commands ran after media removal. The recipient needs working Engram 3.13.2 and managed Python 3.12. Only the maintainer needs the source checkout. The kit contains the guide and ten public release files, including the two original ZIPs, licenses and inventories.

The tested Windows ZIP has SHA-256 `05e22485b969e1782d1ae2b6a4b7732e71a1095abf4c81f980b8ee2f07ae599e`. An initial Linux build placed SHA256SUMS first. Explicit case-insensitive member ordering reproduced the Windows digest on Linux. Compare this digest only for this revision of the guide and pack inputs. The outer ZIP is a pilot artifact. The installed client verifies the inner ZIPs against its signed catalog. T104 still requires actual distribution and support reconciliation.

#### Offline runtime wheels in the Windows guest

The extended drill adds the reviewed PyPA bootstrap and 15 Windows wheels to the five app inputs before computing the outer digest. Download with required hashes from the [Windows CPython 3.15 lock](../../../_sys/defaults/windows-bootstrap-cp315.lock.txt) in the committed defaults. The default five-input drill stays independent of pip. The embedded interpreter runs `core/bootstrap_pip.py --verify-offline FOLDER` for preflight and `--offline FOLDER` for the disposable pip install. Each checks the seed and exact wheel set against the shipped policy, including the package name and version associated with each wheel hash. A lock supplied beside the wheels has no authority. The offline seed disables index access, pip cache and inherited pip settings. In the disconnected guest, verify the copied wheels again before executing pip. Use a fresh embedded Python tree to install pip and virtualenv, create a virtual environment without downloads and install the four baseline packages from the shipped runtime pins. Install distlib explicitly as a user-requested extra in the disposable venv. Run the update plan's snapshot step. Withhold the distlib wheel and require target preflight to fail before moving the venv. Return distlib and withhold setuptools separately. Require the offline build dependency hint without a source path. Compare the original package versions and editable bindings after each refusal. Return setuptools and repeat preflight. Run the quarantine, venv creation and restore steps against the saved snapshot. Compare all package names and versions and require distlib to remain explicitly requested. Move the local wheel folder away before pip check and the import probes. Require `offline_snapshot_replay`, `missing_wheel_blocked`, `missing_build_wheel_blocked`, `offline_wheel_bootstrap` and `wheelhouse_detached` in the disconnected job. This scoped rebuild keeps the interpreter fixed.

The wheel lock also supplies setuptools for an isolated editable build. Install a disposable project from a folder containing a space. Check its actual import path in isolated mode before the snapshot. After rebuilding and detaching the wheels, edit the original module and verify that a new process imports the same file and sees the new value without reinstalling. Require `offline_editable_replay` and `source_edit_visible`. Never mount a developer checkout or private source in this job. An actual user snapshot and a signed independent distribution require separate qualification.

#### Released client in the disconnected Windows guest

The automated disconnected job adds the published 3.13.2 portable ZIP and the independently built rescue ZIP to the read-only mount on the preparation host. Keep these two legacy files outside the extended drill ZIP and check their pinned digests independently. Run the existing `--disconnected` command to include both exercises. The guest must fail if either extra file is missing or its SHA-256 differs. There is no connected retry.

The second exercise starts with a fresh temporary copy of the released client. The harness supplies the launcher and managed Python 3.12 prerequisite. Before extracting rescue media in the isolated guest, attempt the original download for one pack per root. Require `Pack download failed`, no registry, no cached ZIP or partial download and one `blocked_legacy_download` per pack. A policy error or a different failed command does not count. The connected rehearsal skips this network attempt. Check the empty pack list and verify both local archives before installation. Run twice in separate clean roots, retaining ContentFlow in one and AI in the other. Install the retained pack, write a disposable settings marker and move its ZIP away. Require the client to reject a truncated ZIP for the missing pack. Retry verification with an intact copy. Both checks must preserve the original registry entry and marker without activating the missing pack. Install only that missing pack. After moving the extracted rescue folder, run both generated launchers and compare the original signed policy files byte for byte. Check the retained entry and marker again. Require both `retained_contentflow` and `retained_ai` along with `partial_rescue`, `rescue_digest`, `legacy_cli`, `rescue_from_engram`, `released_policy_unchanged` and the final isolation result in the same job. This covers a missing pack cache. Public delivery of the rescue kit and per-caller reconciliation remain NOT_RUN for T104.

#### Prepare the unsigned transition offline

On Windows, run this from the reviewed development checkout with a new output path outside the checkout. The existing package builder excludes pack ZIPs from the core distribution. Keep the release media separate.

```bat
python -I -B tools\release\pack_catalog.py prepare-transition --root . --out D:\Review\pack-media
```

The command verifies the shipped signature, both active Lite manifest references and the public recovery export. It restores the 20 reviewed files under `releases`, checks both current ZIP inventories and emits `manifests` plus `draft.json` for the existing catalog builder. At sequence 3 this proposes sequence 4 with the same expiration, publishers, manifest hashes and versioned filenames. Only the release repository changes in the two references. A changed source set requires fresh review. An existing output is refused. The tool never signs, uploads, replaces the installed catalog or authorizes retirement.

For the paired offline rehearsal, create a Python subfolder under the prepared media. Copy the Windows x64 install-only archive matching the supported 3.12 entry in [_sys/defaults/python-offline-artifacts.json](../../../_sys/defaults/python-offline-artifacts.json) from the reviewed runtime cache. At release 20261215 the relative path is `python/cpython-3.12.16+20261215-x86_64-pc-windows-msvc-install_only.tar.gz`. Keep the original filename. Follow the [pre-install check](README.md#local-pack-media) on the destination copy.

The default check reads the offline runtime pin and signed catalog from the supplied target root. It requires exactly one supported 3.12 artifact and uses the installer's pin parser. It reports missing, linked, unreadable and damaged inputs together without following links. It checks runtime size and SHA-256 and validates both ZIPs against the signed manifests. It ignores the unsigned draft.

For [the clean rehearsal](README.md#rehearse-a-clean-offline-selection), also put the embedded archive from the Python entry in `_sys/defaults/runtimes.json` at `python/python-3.15.3-embed-amd64.zip` and the current Pandoc ZIP from `_sys/defaults/apps.json` at `pandoc.zip`. Use the exact engine filename for the reviewed revision. The `--clean` check validates both extra digests. The offline rehearsal copies only the five selected inputs. Require both `missing_runtime_and_pack` and `damaged_converter_reported` from the same failed preflight, followed by a successful check after restoring the three files. The default CI path downloads the two extras before the drill and also exercises the reader bridge and historical clients. The audit hook covers the Python parent only. Record machine isolation separately.

T097 requires verified independent signed URLs and a compatibility check for both the actual installer and updater. T098 and T099 require isolated clean environments and a verified candidate. The regular Windows rehearsal invokes the portable builder on a temporary copy of committed files, checks the resulting digest and extracts into a new directory. Require `fresh_portable_extraction` and the pilot digest. Do not distribute this archive. The standalone drill supplies its own interpreter and committed code. After apps-only initialization, the harness runs `engram apps enable-packs --offline` twice. Require identical manifest bytes, `offline_pack_launcher` and `full_setup_blocked` before managed Python installation. It runs managed Python installation, pack refusal and retry, listing and conversion through engram.cmd. Both generated pack commands must work after the copied media moves. Only the separate pip exercise and the released 3.13.2 client use pre-staged launcher fixtures. The regular Windows job restricts the child PATH to Windows directories. The separate disconnected job checks the guest independently. Neither qualifies a production distribution.

#### Disconnected Windows drill

In the full rehearsal, require `offline_engine_retry` and `damaged_cache_preserved`. Start with no embedded Python ZIP in the disposable setup cache, then place an interrupted copy there. Both `engram apps init --offline` attempts must name the required ZIP and the retry command without activating either Python engine. Check that the damaged copy is unchanged, move it aside and retry in the same root with verified media. Leave the source kit untouched. This exercises the apps-only entry point. The pack launcher must then start through the [public offline commands](README.md#local-pack-media).

The standard Windows job runs `-VerifyOnly` with a system-only PATH before the full rehearsal. It withholds Pandoc in the temporary extraction, requires the missing filename, restores the file and checks for `No installation.` Require `verify_only` and `missing_converter_blocked`. A separate disconnected guest runs the same verification against the read-only kit. Require `No installation.` and `disconnected_verify_only` before the full rehearsal in a fresh guest. Failure stops the sequence without retrying on the host. A verification-only result cannot qualify either installation gate.

The input entries use the timestamp of engram.cmd from the Git archive. Compare drill_sha256 only for the same commit, inputs and mode. The regular Windows job builds the five-input ZIP and the disconnected job builds the extended ZIP. Copy time and output name must not affect the digest. Different Git versions or checkout settings may change the committed archive. Verify the transferred ZIP against the recorded digest before extraction. Reproducibility alone cannot establish publisher identity.

Run the [automated command](README.md#rehearse-a-clean-offline-selection) on a compatible Windows Server 2022 Docker host. The connected preparation process downloads the runtimes and converter, verifies both Lite ZIPs from Engram, builds the extended kit from committed code and compares the transferred ZIP with the build digest before extraction. It stages the portable ZIP and legacy rescue inputs alongside the extracted kit. It passes only that directory into a disposable Server Core container at `C:\kit` with a read-only mount and `--network none`. PowerShell checks for active non-loopback interfaces at entry and exit. Record the commit, kit digest, interface observations, missing-input result, both pack launches and HTML digest. The sample digest covers decoded UTF-8 text with normalized newlines.

The [delivered candidate procedure](README.md#test-a-delivered-portable-zip) uses local media instead of preparing pilot and legacy artifacts. Supply a digest from a trusted distribution record. Keep it separate from `drill_sha256`, which covers only the test kit. Require both guests to report `Verified portable candidate before setup`. Compare the digest at extraction with the reviewed digest. A pilot run exercises packaging and isolation only. T099 remains NOT_RUN until the independent signed candidate is installed with observed isolation and media retry.

The [first run](https://github.com/greatgc-flow/Engram/actions/runs/50963385309/job/157331041164) reached pack venv creation and rolled back. The [repeat with a short work directory](https://github.com/greatgc-flow/Engram/actions/runs/50963712604/job/157332126609) used `C:\t` for TEMP and TMP. The missing runtime and AI archive were rejected before target creation. Both Lite launches and Pandoc conversion succeeded after the temporary media copy was moved. Both interface checks passed. The original cause was not isolated. Long-root support remains unverified. The host and the read-only input remained available throughout. This proves guest isolation for the drill. Keep T098 and T099 NOT_RUN until the verified independent distribution replaces the harness inputs.

[Windows run 50964273224](https://github.com/greatgc-flow/Engram/actions/runs/50964273224) recorded 3,220 passes and four skips at `3aec18b`. The disconnected guest and connected host both reported sample HTML SHA-256 `d87e78f25ba9cd092033e324e4ff913857e77ed5f421f874e7a52fabc2db13d0`. This comparison covers the fixture only.

Manual maintenance and startup use the [user guide](../../../README.md). Engram verifies the local CLI version independently. The [manual maintenance tests](../../../_sys/tests/unit/test_manual_update.py) cover missing and stale consumer reports, simulated installs and rollback. PeerHub compatibility testing is an optional downstream step. Live peer qualification, online rollback on Windows and adoption by released clients remain NOT_RUN. No retirement gate changes.

#### Compare the delivered channels

Use three distinct directories after obtaining the reviewed reference, a fresh extraction of the portable ZIP before first launch and the result of a real update. The fresh tree must not contain live runtimes.json or tool-catalog.v1.json files in the system directory. These would override the reviewed defaults. If setup has already run, extract another copy into an empty directory. Leave existing user configuration in the updated tree untouched. The reference must be trusted independently because its catalog verifier runs locally. Never designate an unreviewed delivery as the reference.

```bat
python -I -B tools\release\pack_catalog.py check-channels --root D:\Reviewed --fresh D:\Fresh --updated D:\Updated
```

The tool checks the reference signature, compares the catalog, signature, trust file and reader bytes in both deliveries, and validates both active manifests and version-specific Engram URLs. It also compares the root engram.cmd, core version, update helper, runtime requirements, installed pack reader, Python manager, dispatch configuration and scripts, app and Python CLI modules, app store and environment manifest writer, pack CLI, installer and launcher, bootstrap script, artifact acquisition code, Python provider and installer, runtime defaults, tool and app catalogs and offline pins. Keep engram.cmd beside the system directory even when passing that directory directly. The checker hashes each delivered verifier and its declared dependencies against the trusted policy without executing either delivered copy. All three trees must retain the manifests needed to recognize older installed packs. Compare the active and historical references with the four released manifests in `packs/releases.json`, even if every channel agrees. Reject multiple manifest digests for one release tag. Require a successor to sequence 3 before staging. On December 28 both local development wheels built and launched from an empty Python 3.12 environment with the index disabled. Their packaged source files differ from the released wheels at the same version. For an origin-only move, use the recovered release files unchanged. A build from current source requires new versions and separate review. Restore missing files from the reviewed distribution before staging media. Even if all copies agree, the embedded Python and Pandoc origins must match the exact versioned upstream URLs. The full setup pip bootstrap URL must match https://bootstrap.pypa.io/get-pip.py. The apps-only kit does not download or run pip. It reads the delivered trees without running their binaries. Sequence 3 must fail because both URLs still reference ContentFlow. Matching files alone leave live asset availability, actual update routing and older reader behavior unverified. Retain T097 until those checks pass.

#### Temporary download failures during setup

The [online setup run](https://github.com/greatgc-flow/Engram/actions/runs/51534579184/job/159268691016) encountered HTTP 503 fetching ExifTool after the disconnected job passed. The [SQLite setup run](https://github.com/greatgc-flow/Engram/actions/runs/51628450298/job/159581513184) encountered a connection reset before receiving a response. Before opening the target file, the provisioner retries HTTPS connection resets and HTTP 502, 503 or 504 once after two seconds at the original URL. If the server specifies Retry-After, stop and respect that delay before rerunning setup. Keep redirect and checksum checks unchanged. A second failure stops the download.

#### Retry full setup after a pip failure

Run the same full setup again, even if python.exe was already extracted. After confirming the embedded interpreter version, setup checks pip before dispatch. A working pip needs no bootstrap download. Otherwise setup reuses a verified get-pip.py or stages a download under data/setup-files. It checks the same PyPA digest used for automatic Python update downloads and replaces the cache only after pip runs successfully. If the upstream digest changes, stop and review the new script before updating the shared pin. A cached bootstrap script alone does not supply the pip wheel. Keep normal pip and npm upgrades manual.

For managed Python updates, test a nonempty mismatched script as well as a missing file. Keep the mismatched file intact, use a verified temporary script online and stop before swapping the interpreter offline. See the [environment recovery guide](../../env_resilience_guide.md).

For offline managed Python updates, pre-stage trusted wheels using the [local wheel procedure](../../env_resilience_guide.md#prepare-local-wheels-for-an-offline-python-update). Check get-pip, virtualenv, target dependency resolution and actual restoration against the same directory. The five-file apps-only kit does not include this optional full-environment cache.

#### Stage independent release media

After independent signed assets are available, use an online Windows preparation host with the original repositories blocked. Keep the three reviewed directories separate. Choose a new output folder outside all three.

```bat
python -I -B tools\release\pack_catalog.py check-channels --root D:\Reviewed --fresh D:\Fresh --updated D:\Updated --stage-media D:\Review\candidate-media
python -I -B tools\release\pack_catalog.py check-media --clean --root D:\Reviewed --media D:\Review\candidate-media
```

The first command checks both channels before any download. It uses empty temporary caches for the signed Engram Lite ZIPs, managed Python 3.12, the embedded launcher and portable Pandoc. Only verified files move to the destination. Repeat the second command against the transferred copy before using it offline. Copy the actual files into the kit. The check rejects symbolic links and Windows reparse points from the media root through each required file, even when the original cache is still available and the hashes match. The download step never installs a tool, invokes a system installer or contacts the original pack repository.

The T098 fixture uses the portable ZIP builder with disposable signing material and simulated transfers. It extracts the ZIP into an empty directory. On Windows the core update helper applies the same files to a separate older fixture with synthetic versions. Other platforms only exercise ZIP extraction. The test checks omission of build-machine settings, preservation of a user override, a damaged engine and an existing output directory. Clean media checks use shipped defaults only, even when local configuration is unreadable. Live independent downloads, clean installation of the actual candidate and disconnected recovery of that candidate remain NOT_RUN. Retain the network observations and candidate digest separately.

**Shared release controls and staged fallback**

1. Before moving or retiring anything export recoverable repositories with all branches/tags, unmerged PR refs, LFS if present, release assets, issue/PR metadata and required CI evidence. Independently inventory external download URLs, package indexes, install docs, workflows and downstream references. Restore in an isolated workspace and compare digests. Keep a separate archive for private material. Check permission and license boundaries before each import.
2. The baseline _sys/core/pack_update_catalog.py restricted _SOURCE_PREFIX to /greatgc-flow/ContentFlow/releases/download/. _sys/core/pack_artifact.py enforces this on acquisition. For the staged fallback, first ship a compatible Engram client allowing exactly the old path and the new /greatgc-flow/Engram/releases/download/ path with the existing host and redirect restrictions. In this fallback keep old signed URLs at this step. Test encoded path variations, nonmember repositories and downgrade refusal. Do not broaden to all GitHub.
3. Copy or reproducibly rebuild permitted assets at the new location. For ContentFlow preserve three release versions and AI one, five sidecars/payload files per release. Compare all 20 files including checksums and license evidence. See [the rehearsal](README.md#migration-rehearsal--2026-12-14) for all 20 verified historical files. Rebuilding different bytes needs a new version, digest and approval. Aegis is a tracked ZIP separate from the PortaKit release. Check its SHA-256 against the pin and restore its build path and notices.
4. Have the owner sign an incremented, nonexpired catalog under existing publisher and key controls. Baseline sequence is 3. Use the current monotonic successor at signing. Ship only to compatible clients. Preserve old bytes and signed-history evidence. Never edit a signed catalog in place or copy signing secrets. Rollback uses an approved higher-sequence correction, never a sequence downgrade.
5. Rehearse without access to source repositories on fresh, upgraded and offline systems. Exercise 0.2.0 → 0.2.1 patch and 0.1.0 migration with verify-only, retained data, close, remove and reinstall. Prove missing ZIP recovery. Verify old clients either have a working old URL or a tested upgrade/manual recovery route. Record unresolved old-client dependencies as retirement blockers.
6. For a fresh installation use the user procedure above. For an existing slot transition compare imports in shadow mode, export a receipt map, explicitly adopt one owner per slot and keep the old tree read-only. Never recursively delete legacy folders. Old absolute paths and standalone tools remain external until verified. On divergence restore the old binding and route to the prior owner. For standalone ContentFlow, preserve explicit tools-dir, CONTENTFLOW_TOOLS_DIR, managed slot and LocalAppData fallback order where applicable.
7. Only consider archive after proof of parity, restore rehearsal, privacy/license sign-off, release approvals and a communicated support window. Prefer archive while any released client points at old URLs. Deletion is a fresh, separate owner decision after zero unresolved dependencies. Do not conflate repository deletion with installed software removal.

## 3. Measurable completion

No missing admitted ID, unknown owner, silent host write, implicit network fallback, unreviewed external install, orphaned critical issue, or unrecoverable active generation. Require all relevant acceptance cases plus existing Engram regressions and imported adapter suites to pass with traceable receipts before making matching support claims. A passing design audit is enough to begin RED only.

## 4. Review checkpoint on 2026-12-16

The 2026-12-16 checkpoint covered 94/96 scoped cases (97.9%). This measures the acceptance matrix only. It does not measure production readiness or authorize retirement. See the [scope of each rehearsal](README.md#scoped-evidence-on-2026-12-16). Retain manual distribution management and the separate installer cache.

| Source | Decision | Independent evidence still needed |
|---|---|---|
| ContentFlow at 01bd1395 | HOLD | Head matches the restored tree manifest. Both signed source URLs still require the original repository. Complete released client replacement or recovery, history preservation and deployable restore proof. |
| PortaKit at 3597bbc2 | HOLD | Head matches the restored tree manifest. Validate installed plugins, settings and launchers with real clients. Preserve discussions, refs and CI records and demonstrate released replacement coverage. |
| Operator-owned inputs | HOLD | Keep the review local. Require separate restore, lock and runtime evidence and explicit owner disposition. |

### Source retirement on December 30

After the operator's explicit confirmation, the original GitHub repositories of ContentFlow and PortaKit were deleted on 2026-12-30, one at a time. Immediately before each deletion, the advertised refs still equalled the inventory (23 and 151). After each deletion, the host answered 404 for that repository, and Engram and unrelated repositories stayed reachable.

After each deletion, the digests of the retained backups were unchanged and the public kit's verifier passed in a fresh extraction. The bundles restored offline with 132 and 966 commits and clean `git fsck --full --strict`, and `packs/restore_sources.py` reported a match. The rebuilt rescue kit SHA-256 is still `05e22485b969e1782d1ae2b6a4b7732e71a1095abf4c81f980b8ee2f07ae599e`, and the pinned Engram archive still downloads with `e36457d0793c7fc0966b9b42f50f805317475d96af03ef73fb0641a5b120fa16`. The v0.3.0 archive made from the PortaKit bundle has 158 files, and the Aegis archive in the restored snapshot and the Engram copy are both `26f955a833ebbb6b0e32c685deb35355c293e0b3fb0c68ffbfd8d11bbc77e2dc`.

As accepted on December 29, the two signed 3.13.2 pack URLs now answer 404 (measured for the ContentFlow 0.2.1 URL), so automatic pack downloads on 3.13.2 have stopped. The supported route for a missing Lite pack is [manual ZIP installation](README.md#get-the-3132-packs-without-a-local-kit). Links in earlier sections to the retired hosts (repository pages, pull requests, and the delivered tag ZIP) no longer resolve; the retained backup holds the history, the hosting records, and the release files. PortaKit issues 25, 27 and 36 were open at retirement; their threads are in the records and their dispositions in [PortaKit selection and issue review on 2026-12-19](#portakit-selection-and-issue-review-on-2026-12-19).

The operator-owned source was retired in the same step; its record stays private.

The score stays 99/104 (95.19). T097, T098, T099, T101 and T104 stay NOT_RUN and are tracked as product qualification. No merge to main, signing, release or archive was made, and the signed catalog of 3.13.2 is unchanged. Local copies and backups were not deleted.

### Upgrade continuity gate on December 30

The updater accepts only a strictly newer release, and the gate skipped the case where the checked-in version equalled the latest release. No test covered the step from that latest release to this branch.
The gate now uses the latest published release as baseline and a CI-built candidate with a test-only higher version. It checks a seeded installation, continuity assertions and exact-tree rollback.
A manual run on a ref that is neither a tag nor the default branch is a rehearsal and writes no attestation; every other run retains attestation.
The defect test first failed because rollback left a candidate-only empty directory. The checkout helper now removes directories created by the update, deepest first, only when empty.
An update starting from the installed release still rolls back through that release's own helper. Its remaining empty directories are listed in the receipt; every other tree difference fails.
The local offline suite passed: 45 tests. The score remains 99/104; `acceptance.csv` is unchanged.
The first hosted run failed in the unit tests on a module that the CI environment does not have (2 failed, 3,393 passed); the tests no longer need it; the hosted gate result follows with the next record.

The tested commit `0545d485` is version 3.13.3 (unreleased). It includes the read-only preflight (`tools/in_place_update/preflight.py`), settings override layer (`_sys/core/env_overrides.py`, `tools/in_place_update/settings_import.py`), and a gate harness that carries its imports into the disconnected guest.

Hosted gate run `52701536780` on this commit succeeded for CI (including the full unit suite), `build-candidate`, `winget-smoke` and `clean-room-hosted`; promotion was skipped. `upgrade-gate` failed during guest continuity rehearsal, after the guest started, with `a supported Engram environment manifest is required for registry ownership`. The cause has not been examined. The step from the latest release to this branch has still never passed in the hosted gate.

A local rehearsal in a disposable Windows Sandbox without a network interface used release 3.13.2 portable ZIP (SHA-256 `a6e578d45af36a7bcdc822f4ce3654dc559c477f1012f496e3ab601527cb4ac7`) and the candidate ZIP from that gate run (SHA-256 `fd2afe41d3e91f4b23d1021f52b44bbf5d8401292d775e1b849705d1a054afa5`), updated with the released client's own update command. The update completed to 3.13.3; seeded files survived. The settings file was replaced, with a backup kept.

After an injected failure, the released rollback left files behind. Restoring a full copy taken before update returned the inventoried tree with zero differences in paths, sizes and hashes. ACLs, timestamps and links were not compared. Normal client use after update was not shown; only an offline inventory command passed.

For the one-time transition of existing installations, use a full copy of the installation folder made before update as rollback; do not rely on the product's own rollback. Open before merge: the `upgrade-gate` failure, rollback leftovers from the released helper, and normal client use after update. The score remains 99/104; T097, T098, T099, T101 and T104 remain NOT_RUN.

### Source check on December 30

Fresh mirrors compared against the two retained backups on 2026-12-30 matched the recorded source states. ContentFlow at `01bd1395` retained 132 commits, 23 advertised refs including 18 PR heads, 213 files at head, and four releases with 20 files whose digests match. Its issue, pull, comment, review, release and workflow run records equal the backup. ContentFlow has no LFS, submodule, wiki, pages, secrets, variables, hooks, deploy keys, environments, forks or hosted attachments.

PortaKit at `3597bbc2` retained 966 commits, 151 advertised refs including 141 PR heads, 206 files at head, and one release without attachments. Its records equal the backup, including 12 submitted reviews compared by state, time and body. Issues 25, 27 and 36 remain open. PortaKit has the same absences.

For both repositories, the fresh mirror and offline bundle restore passed `git fsck --full --strict`, `git bundle verify`, the same reachable object set, and `packs/review_migration.py --check-bundle` with the live inventory and the records. New since the backup, 25 unexpired ContentFlow Actions artifacts (four pack asset sets and 21 install receipts) were saved to the independent store and their digests match. They expire on the host by March 2027 in any case.

Among the account's 21 other repositories, only Engram names a source (the signed catalog URLs at main `167d18cb`, tests and documents). The operator accepted that automatic 3.13.2 pack downloads stop; manual ZIP installation is the supported route.

The recovery inputs are unchanged. The pinned archive SHA-256 is `e36457d0793c7fc0966b9b42f50f805317475d96af03ef73fb0641a5b120fa16` from the pinned URL, the checkout and the backup. The rebuilt rescue kit SHA-256 is `05e22485b969e1782d1ae2b6a4b7732e71a1095abf4c81f980b8ee2f07ae599e`. The Aegis archive SHA-256 is `26f955a833ebbb6b0e32c685deb35355c293e0b3fb0c68ffbfd8d11bbc77e2dc`. The Windows drills were not repeated because the inputs are unchanged and the runs at `117a7f17` passed ([52536050272](https://github.com/greatgc-flow/Engram/actions/runs/52536050272) and [52536050296](https://github.com/greatgc-flow/Engram/actions/runs/52536050296)).

The operator-owned source was compared separately; its record stays private. The score stays 99/104 (95.19). The five NOT_RUN rows are product qualification and are tracked apart from the source-only decision. Deletion is the owner's separate action and is recorded after it happens.

Rechecked 225 Windows package rows on December 30. All 28 rows outside the provider matched. Among the 197 provider pins, 172 matched, 17 had newer candidates, and the eight OpenTelemetry stable replacements remain NOT_RUN. Resolving the lower bounds of the newer candidates against the other fixed pins kept all 197 names and advanced seven: anyio 4.16.0 to 4.17.0; boto3 1.45.9 to 1.45.10; botocore 1.45.9 to 1.45.10; fastapi 0.170.2 to 0.170.4; litellm 1.115.1 to 1.116.0; regex 2026.12.31 to 2026.12.32; typer 0.30.3 to 0.31.1. Each selected wheel name and SHA-256 matched its non-yanked PyPI record and passed an offline replay with required hashes. The lock and its pinned digest in the Windows probe were updated; the two lock guard tests failed with the stale digest, and four tests with two subtests passed with the new one. The remaining ten candidates stay outside this solution. The check is now a script with a self-test that replays saved index answers, kept with the recovery evidence outside this repository. The Windows provider proof for this lock is the CI run of the commit that carries it; its result is not stated here.

### Source decisions on December 29

This decision covers source preservation and recovery for a single operator with no reported jobs that directly call the originals. The operator accepts manual ZIP installation only for missing 3.13.2 packs. Loss of the original host will break automatic 3.13.2 pack downloads. Reopen this decision if another caller, an automated install requirement or a new source revision appears. Archive, deletion and publication still require separate approval.

Review only dependencies of the source under consideration. Keep 99/104 (95.19/100) until actual field evidence changes the [acceptance matrix](acceptance.csv). Do not require unrelated feature work or a release of another source to preserve history. Check the latest ref and record comparison again before a decision.

| Source | Decision | Remaining work for that source |
|---|---|---|
| ContentFlow | Source recovery ready for the reviewed scope | Retain the independent backup and [manual ZIP instructions](README.md#get-the-3132-packs-without-a-local-kit). The existing signed URLs remain unchanged. |
| PortaKit | Source recovery ready for the reviewed scope | No reported direct downstream jobs. Retain the independent backup, [local archive route](README.md#recover-aegis-with-the-original-portakit-installer) and [issue dispositions](#portakit-selection-and-issue-review-on-2026-12-19). Recheck for changes before owner action. |
| Operator-owned source | Assessed separately | Keep the decision, source, history and recovery evidence private. A Git restore alone cannot establish application or data recovery. |

ContentFlow 01bd1395 restored 132 commits and all 23 advertised refs including 18 PR heads. All 20 assets across four releases matched. The [isolated 3.13.2 rehearsal](https://github.com/greatgc-flow/Engram/actions/runs/52533440634/job/162532523345) used the Engram copy with no original download or prior rescue ZIP. Both orders passed. Keep the complete public export with its external digest, including the release archive, Git bundles and hosting records. Recheck all 174 refs and any updated discussions before acting. Earlier HOLD entries below document previous decisions.

PortaKit 3597bbc2 restored 966 commits and all 151 advertised refs including 141 PR heads. The public kit preserves five issues, 116 comments, twelve submitted reviews and the MIT license. Issues 25, 27 and 36 remain open with 34, 20 and 10 comments. No standalone assets were attached to v0.3.0. The [delivered tag ZIP](https://github.com/greatgc-flow/portakit/archive/refs/tags/v0.3.0.zip) matched all 158 paths and file bodies recovered from the bundle. Compare extracted contents because ZIP container metadata may differ. All 19 released tool records remain unchanged in the snapshot. No released tool or plugin URL requires the source repository.

Only the later snapshot adds Aegis. Its SHA-256 matched the live Engram mirror, the recovered source and both catalogs. The [isolated Windows run](https://github.com/greatgc-flow/Engram/actions/runs/52457713312/job/162278864961) blocked a damaged ZIP, installed all seven verified files through the original client, detached the supplied copy and loaded version 4.1.0-ps2. Both 3.13.2 rescue orders and the missing Python retry passed. The [native provider](https://github.com/greatgc-flow/Engram/actions/runs/52457713307) passed with fastavro 1.15.0. Source recovery readiness does not certify interactive desktop behavior, a released Engram replacement, a complete T104 packet or authorization to retire a repository.

Keep T099 and T101 open for their respective field checks. An unrelated disconnected install or model migration need not delay a source that has no such dependency. Document the scope and communicate the replacement before any separate owner action.

[Windows at 8f8ba550](https://github.com/greatgc-flow/Engram/actions/runs/52452185931) passed 3,370 tests with four skips, four warnings and 173 subtests. The [provider proof](https://github.com/greatgc-flow/Engram/actions/runs/52452185952) passed. The Engram-hosted Aegis archive matched the original pin and all seven files are available for offline recovery. The Windows pilot checks damaged media, a fresh install, the receipt, every installed byte and library version with the network disabled. See [PR 199](https://github.com/greatgc-flow/Engram/pull/199) for results.

### Empty-cache recovery from Engram on December 29

The [9b930b3 Windows drill](https://github.com/greatgc-flow/Engram/actions/runs/52532652495/job/162529825719) fetched the pinned archive before isolation. With the network disabled and empty caches, each attempted original download failed cleanly. The surviving command ran in both partial states. After a truncated second ZIP was rejected, both installation orders succeeded and the commands ran after detachment. The signed policy stayed unchanged. The drill uses Python for extraction. The PowerShell example below the [download link](README.md#get-the-3132-packs-without-a-local-kit) is a manual alternative.

Rechecked 225 Windows package rows. All 28 outside the provider matched. Among the previous 197 provider pins, 178 matched, eleven had newer candidates and eight OpenTelemetry stable replacements remain NOT_RUN. Resolving those eleven lower bounds against the other fixed pins retained all 197 names and advanced only FastAPI from 0.170.1 to 0.170.2. Its wheel and the unchanged fastavro 1.15.0 CPython 3.14 x64 wheel matched the non-yanked PyPI hashes and passed offline hash replay. The [refreshed Windows proof](https://github.com/greatgc-flow/Engram/actions/runs/52533440593/job/162532523044) passed with 197 wheels, pip check and a fresh PostgreSQL and pgvector restore.

The [pinned Engram download](README.md#get-the-3132-packs-without-a-local-kit) matched the public recovery kit's releases.zip and the reviewed checkout byte for byte. The outer SHA-256 is `e36457d0793c7fc0966b9b42f50f805317475d96af03ef73fb0641a5b120fa16`. The ordinary 3.13.2 reader still verifies each selected ZIP against sequence 3. An empty-cache recipient can use this route without relying on the original source or preparing a kit from Git.

For the default disconnected drill require `rescue_kit` equal to `Engram mirror` in the preparation log. The host downloads the pinned archive to a fresh directory. The guest checks it again and opens it only after the original online install fails. Require both retained launch checks, both damaged second ZIP rejections, unchanged policy and both launches after media removal. The ordinary Windows job still exercises the generated kit. Explicit `--rescue-kit` exercises the received file separately. See [PR 199](https://github.com/greatgc-flow/Engram/pull/199) for results.

Only the source recovery decision uses this reduced support scope. The broader release checks T097–T099, private cross-host check T101 and full client transition T104 remain NOT_RUN. Neither the manual path nor the readiness decision changes the signed download URLs.

### December 29 release review

The [c74f317 offline job](https://github.com/greatgc-flow/Engram/actions/runs/52451552232/job/162258645061) compared the same 139-file pilot against the kit in both Windows guests. Both Lite commands, detached conversion, wheel replay and both 3.13.2 rescue orders passed. The [provider proof](https://github.com/greatgc-flow/Engram/actions/runs/52451552223) passed. For later results use [PR 199](https://github.com/greatgc-flow/Engram/pull/199).

For T098 retain the five verified inputs with [the clean install option](README.md#test-a-delivered-portable-zip) to avoid downloading them again for T099. A supplied ZIP must pass the offline comparison in both guests, including independent origins. In the public Python install command require the missing managed archive name, unchanged installation identity and no published managed Python registry before retry. Require `offline_managed_retry` after the archive returns. Keep the internal sequence 3 pilot separate.

The released v3.13.2 ZIP matched its external digest and 127-file inventory. The signed catalog, signature and trust file match main at 167d18cb. Verification of the domain-prefixed catalog passed. Both URLs still require ContentFlow. The public recovery ZIP matched SHA-256 `0377f5f6d4af33be034f43be9486634b06177651aca036248514872b83dcdfab`. Both bare restores matched all 174 live refs. The release inventories matched four ContentFlow releases with 20 assets and one PortaKit release without attachments. The received rescue kit matched the reproducible export. The three [source decisions](#december-28-release-review) remain HOLD. PortaKit issues 25, 27 and 36 remain open. The private checker now rejects public bytes even when the recorded and supplied replacements differ. No second-host result was supplied.

The [39e3cdf Windows run](https://github.com/greatgc-flow/Engram/actions/runs/52432649442) passed 3,356 tests with four skips, four warnings and 173 subtests. The [provider run](https://github.com/greatgc-flow/Engram/actions/runs/52432649429) passed. At 61049df the [isolated Windows guest](https://github.com/greatgc-flow/Engram/actions/runs/52436186506/job/162207733672) verified all 139 pilot files before setup. Both Lite commands, conversion and both rescue orders passed. The [provider proof](https://github.com/greatgc-flow/Engram/actions/runs/52436186455) passed. See [PR 199](https://github.com/greatgc-flow/Engram/pull/199) for subsequent Windows results.

The [clean install command](README.md#test-a-delivered-portable-zip) now binds channel comparison and installation to one ZIP. The actual 3.13.2 portable ZIP matched the published SHA-256 and all 127 listed files. Its sequence 3 still depends on ContentFlow twice, as does main at 167d18cb. The received [rescue kit](README.md#prepare-rescue-media-from-source) matched the reproducible export byte for byte. The supplied-kit staging test does not establish public delivery. Keep all five open rows NOT_RUN.

Rechecked 225 index rows. All 28 outside the provider matched. Of 197 provider pins, 179 matched, ten had newer stable candidates and eight OpenTelemetry stable replacements remain NOT_RUN. Repeating the lower-bound resolution retained all 197 pins. The fastavro 1.15.0 cp314 Windows x64 wheel passed hash verification on download and a second no-index replay. Rechecked all 52 selections using release metadata, pinned bytes or the two local pack versions. Preserve the historical jq mapping separately from its current core owner.

The public backup passed the external digest, internal inventory, 174 live refs, 159 PR heads, 129 comments and 20 assets. PortaKit issues 25, 27 and 36 remain open. No private inputs were added. The local restore check now excludes the declared public digest even when release verification is pending.

Reproduce the Linux subset from the root with the development requirements and compatible runtime dependencies. The two suites remain separate.

```sh
python -m pytest -q _sys/tests/unit/test_apps*.py _sys/tests/unit/test_pack*.py _sys/tests/unit/test_bootstrap_python_policy.py _sys/tests/unit/test_manual_update.py _sys/tests/unit/test_portability_invariants_tdd.py _sys/tests/unit/test_python_install.py -p no:cacheprovider
(cd packs/contentflow && PYTHONPATH=.:.. python -m pytest -q tests -p no:cacheprovider)
```

The first suite passed 450 with 33 skips and the second passed 126 with two skips on CPython 3.12.16. Both reported one third-party pytest deprecation warning. Run the additional cmd.exe bootstrap declarations on Windows.

[Windows CI at 5e14ab5](https://github.com/greatgc-flow/Engram/actions/runs/52423633233) passed 3,353 tests with four skips, four warnings and 173 passing subtests. The restored AI Lite wheel and the native CPU probe generated local responses using a public model. Both exports passed the private inference checker on one Linux host. A different model digest failed. This does not establish private cross-host recovery. The [disconnected run](https://github.com/greatgc-flow/Engram/actions/runs/52431275849/job/162191106018) verified the pilot ZIP in both guests. The extraction digest matched the staged bytes, both Lite commands ran and the offline conversion passed.

The [offline Windows run](https://github.com/greatgc-flow/Engram/actions/runs/52421635900/job/162158794810) at 1a8fbf5 used the public pack launcher setup. It passed both Lite commands and conversion without a network or a writable kit. [Channel and wheel checks](https://github.com/greatgc-flow/Engram/actions/runs/52422069213/job/162160231992) passed at 78724b3. The [disconnected guest](https://github.com/greatgc-flow/Engram/actions/runs/52422977253/job/162163306526) passed `blocked_second_download` and `retained_launch` for each install order. The failed second download must preserve the registry, cached ZIPs and settings. Re-run the surviving command before local rescue. See [PR 199](https://github.com/greatgc-flow/Engram/pull/199) for the final Windows and provider results.

Repeat the December 25 dependency procedure. Of 225 index rows, 28 outside the provider matched. Among 197 provider rows, 171 matched, 18 had newer candidates and eight OpenTelemetry stable replacements remain NOT_RUN. Resolve the 18 lower bounds together. The solution retained all names and advanced boto3, botocore, fastapi, fastmcp, fastmcp-slim, httpcore2, httpx2, numpy, typer and uncalled-for. All ten Windows-compatible wheel filenames, non-yanked PyPI digests and offline hash replays matched. The [native provider run](https://github.com/greatgc-flow/Engram/actions/runs/52422337580) passed with that lock. Rechecked the 52 catalog entries using publisher metadata, payload hashes and the two local Lite versions. Keep the existing whisper.cpp Windows ZIP. The latest tag still lacks that asset. Manual tools and system installers retain their separate owners.

Replay the December 28 public backup using its verifier. All 23 ContentFlow and 151 PortaKit refs matched the live inventory. The recovered trees and all 20 release files matched. The rescue ZIP reproduced the December 21 digest. Main 167d18cb and v3.13.2 still use the old origins. The three source decisions below remain HOLD. No independent candidate, published rescue route, reconciled field inventory or private second-host proof has been supplied.

Score the unique rows in [acceptance.csv](acceptance.csv) with `100 * PASS / total`. The 99 passes across 104 cases give 95.19/100. W7 remains 3/8. T097, T098, T099, T101 and T104 remain NOT_RUN. The December 29 technical target is conditional on external evidence. Review each source separately in early to mid-January 2027 if release and field evidence is available.

A second December 29 check found fastavro 1.15.0 published at 01:45 UTC after the first index query. Repeating the 197-package Windows resolution changed only that row. The CPython 3.14 win_amd64 filename, PyPI SHA-256 and offline hash replay matched. The released 3.13.2 ZIP still matches its official digest and carries the original signed sequence 3 URLs. The candidate option has fixture coverage. A delivered independent distribution remains NOT_RUN.

### December 28 release review

The branch has 99 scoped passes across 104 unique cases (95.19/100), including 3/8 in W7. Use the [acceptance rows](acceptance.csv) and count all NOT_RUN cases in the denominator. The [Windows rehearsal](https://github.com/greatgc-flow/Engram/actions/runs/52309151299) and [provider run](https://github.com/greatgc-flow/Engram/actions/runs/52309151310) at cd81b9f cover the code changes. Check the latest revision on [PR 199](https://github.com/greatgc-flow/Engram/pull/199) for final job status.

| Source | Status | Evidence still needed |
|---|---|---|
| ContentFlow | HOLD | Main 167d18cb and latest release v3.13.2 depend on the original URLs. T097 needs the authorized signed successor and actual delivery to compatible readers. T098 and T099 need clean and disconnected installation of those delivered bytes. T104 needs published rescue and matching support records. |
| PortaKit | HOLD | Reconcile open issues 25, 27 and 36 with the released picker, tools and plugin behavior. Verify deployed shortcuts, jobs, settings and plugin routes against an independent support inventory under T104. |
| Private operator inputs | HOLD | T101 requires an authorized second host, detached original storage, a verified backup, actual inference and matching retrieval. Retain all identities, inputs and results locally. Check the replacement and support evidence independently. |

The [disconnected guest](https://github.com/greatgc-flow/Engram/actions/runs/52309151299/job/161775053070) verified the 21-input kit before installation in a separate guest. Both Lite commands and the sample conversion passed. Missing distlib and setuptools blocked replay separately. The completed replay retained 11 versions and the editable binding. On 3.13.2 the two original downloads failed with empty caches. Both rescue orders then passed, including rejection of the truncated second pack. The [provider proof](https://github.com/greatgc-flow/Engram/actions/runs/52309151310/job/161775052984) passed with the revised lock. These checks use disposable public inputs.

Replayed both public bundles and matched all 174 branch, tag and pull head refs against GitHub. Compared issue and pull inventories, comment counts and records, all 12 submitted review records, published assets, 760 workflow run IDs and outcomes, and the latest five job records across both sources. The saved releases ZIP matched the in-tree recovery copy byte for byte. Keep a separate durable copy and repeat the live check before retirement. Review licenses, privacy and the communicated support window for each source. A complete packet still requires separate owner decisions.

Repeat the December 27 Windows index procedure for 225 rows. Of 197 provider pins, 173 matched and 16 had newer candidates. Eight OpenTelemetry prerelease rows still have no verified stable replacement. The unchanged 197-name solution advances annotated-types, fastapi, httpcore2, httpx2, regex and sse-starlette. The regex 2026.12.31 wheel was published on December 28 UTC. Compare the six Windows-compatible wheel names and SHA-256 values with non-yanked PyPI records, then replay with no index and required hashes. Both checks passed. The CPython 3.15 lock also advances annotated-types. All 15 bootstrap wheels resolved together and replayed offline. The remaining 27 non-provider rows matched before refresh.

Rechecked 52 app records using publisher metadata, pinned payload checks or the in-tree Lite versions. Retain whisper.cpp b5907 because the v1.9.6 release lacks the required Windows ZIP. Keep manual updates, user overrides and separate system installer staging. The December 29 engineering target and early to mid-January retirement review depend on actual candidate availability, owner authorization and field evidence.

### Offline Git bundle replay on 2026-12-28

Capture the advertised inventory separately as described below. From a verified bare mirror with all pull heads, create a full bundle outside the repository. Choose a fresh filename for each source. Keep approved backup storage separate from the checkout. Compare the digest against a separately retained value after transfer.

```bat
git -C SOURCE bundle create D:\Review\source.bundle HEAD --branches --tags --glob=refs/pull/*/head
python -I packs/review_migration.py --check-bundle D:\Review\source.bundle --advertised-refs advertised.txt
```

The check restores into a temporary bare repository using only local file transport, verifies Git objects and compares branch, tag and pull head IDs with the inventory. To keep a restored copy use `git clone --mirror D:\Review\source.bundle RESTORED` in a new location. Before retirement repeat the live source comparison below, including the default branch. A bundle alone cannot establish inventory freshness or preserve LFS payloads, hosted discussions, CI records or release downloads.

For a public recovery kit, append `--records records/portakit` or `--records records/ContentFlow` to the corresponding bundle command. Supply GitHub snapshots named `issues.json`, `pulls.json`, `issues_comments.json` and `reviews.json`. The last file maps every decimal PR number to its list of submitted reviews. An empty list records a successful lookup with no submissions. Do not substitute an empty list for a failed request. Verify the kit digest separately before trusting its contents.

The December 28 check matched all 159 pull heads in both directions and reconciled 129 issue-thread comments with their parent counts. Submitted review queries returned zero for ContentFlow and twelve COMMENTED reviews for PortaKit. These are not approvals. The checker verifies coverage and counts, not the authenticity or completeness of review bodies. Preserve those bytes through the kit manifest. Individual review threads, CI logs and external attachments require separate review where relevant.

Public replay matched 132 commits and 23 refs for ContentFlow and 966 commits and 151 refs for PortaKit. The negative tests cover a missing advertised PR head and a truncated bundle. No private source was included. Retirement remains on HOLD.

### Git history replay on 2026-12-23

For each public source, start with a fresh bare clone. Fetch PR heads with `git -C SOURCE fetch origin "+refs/pull/*/head:refs/pull/*/head"`. From a separate directory in cmd.exe, capture the advertised inventory with `git -C SOURCE ls-remote --refs origin "refs/heads/*" "refs/tags/*" "refs/pull/*/head" > advertised.txt`. Check the command succeeded and keep this file outside Git. Repeat that inventory immediately before any retirement review.

Run `git clone --mirror --no-local SOURCE RESTORED` into a fresh temporary directory. Run `python -I packs/review_migration.py --compare-history SOURCE RESTORED --advertised-refs advertised.txt` locally. Both full object checks passed. Default branches, selected refs and reachable commit counts matched. A fresh remote inventory matched all 23 ContentFlow and 151 PortaKit refs. Synthetic PR merges are excluded.

| Public source | Branches | Tags | PR heads | Reachable commits | Additional commits from PR heads |
|---|---:|---:|---:|---:|---:|
| ContentFlow | 1 | 4 | 18 | 132 | 0 |
| PortaKit | 1 | 9 | 141 | 966 | 756 |

Require both `git_history` and `advertised_refs` to pass. Omitting the inventory only compares local repositories and misses refs absent from both. The inventory covers refs visible to the operator at capture time. Keep retirement on HOLD. Temporary Git copies leave durable retention, LFS payloads, release assets, conversations and CI records unverified. PortaKit issues 25, 27 and 36 remain open.

On December 25 and 26, fresh public mirror restores passed the advertised comparisons above. On December 26 the default branch and 3.13.2 release still required the two original ContentFlow downloads. PortaKit issues 25, 27 and 36 were open. Review disposition and preserve the discussions before retirement. The two HEAD tree IDs matched the offline reconstruction. Git LFS 3.6.1 reported zero tracked files with `git lfs ls-files --all` in each mirror. Run `python -I packs/restore_sources.py NEW_FOLDER` and `python -I packs/verify_archive.py NEW_FOLDER/releases` to reproduce the separate 20/20 ContentFlow asset comparison. This is a temporary restore test. Retain the source repositories.

Before transfer, run a known query and record the lowercase SHA-256 of its deterministic result in the private `restore` receipt as `expected_retrieval_sha256`. Use a stable record ID or body exported in a fixed encoding and line ending. Exclude scores, timestamps and generated prose. Keep the reference on the source side. On the independent host disconnect original storage, restore the backup, observe local inference and export a fresh result for the same query in the same format.

Before transfer, also record the reviewed model digest as `expected_model_sha256`. On the target use [local generation](../../../packs/ai/README.md) with a non-sensitive prompt. Save the single UTF-8 JSON result locally, review the answer and record its file SHA-256 as `inference_sha256`. Require the expected `model_digest` and a nonempty `response`. A failed status or error invalidates the result. Keep all three private files distinct from each other and from the public replacement. A recorded PASS alone does not prove a generation occurred.

Run `python -I packs/review_migration.py PATH/packet.json --release PATH/REPLACEMENT --backup PATH/COPY --retrieval PATH/RESULT --inference PATH/OUTPUT.json` locally on that host. The checker compares the transferred backup with both recorded backup digests and the result with the pre-transfer digest. Missing, empty, symbolic link or mismatched inputs and reuse of the backup as the result leave restore on HOLD. Exclude the declared public replacement digest from all three private inputs even before a local release copy is available. Keep the packet, files, digests and command history private. Only report the gate status.

For private recovery use an opaque source alias distinct from the two public source names. The `restore` receipt also requires different nonempty `source_host` and `target_host` aliases, matching lowercase `backup_sha256` and `verified_sha256` for the transferred backup, boolean `original_detached` set to true and both `inference` and `retrieval` equal to `PASS`. Keep raw probe output, queries, host identities and evidence outside this repository. Do not populate a result from a fixture. Only the public names ContentFlow and portakit (case insensitive) use the general restore receipt.

Pass a local copy of the exact replacement downloaded through the published route to `--release`. Keep it separate from the original backup. The checker reads the file once without running it. An omitted, unreadable, empty, symlinked or mismatched file leaves all three release gates on HOLD even when the receipts agree. Other gates can still be checked before release. Never substitute a manifest digest, a development build or a locally assembled drill kit for the released bytes.

Record the lowercase SHA-256 of the released replacement artifact as `release_sha256` in the packet and in its `released_clients`, `downstream` and `support_window` receipts. Keep the original source commit in `revision`. For a different release, reassess these three gates together. The `released_clients` receipt must also include a nonempty `guide_reference` for the distributed procedure, `original_blocked: true` and `empty_cache: true`. Record these only after observing a successful recovery without the old source or previously saved downloads. The checker cannot independently confirm publication or the operator's observations.

For each source, have the support reviewer record `supported_callers` in the existing `support_window` receipt from independent support records. Use unique, nonempty local aliases for interactive users, shortcuts and scheduled jobs. Keep the mapping private. An older receipt without this field leaves the support review on HOLD. Recheck the inventory before updating its receipt and packet digest.

Separately list the caller aliases tested during migration in the `downstream` receipt. Supply one verified replacement route per alias. For example, the additional fields for one caller are

```json
{
  "supported_callers": ["job-1"],
  "verified_routes": {
    "job-1": {"route": "side-by-side reinstall", "result": "PASS", "reference": "local-proof-1"}
  }
}
```

Compare the two lists without regard to order. A job omitted from both the downstream list and its routes still blocks that gate if support records include it. Use empty lists in both receipts and an empty route object only after confirming zero callers. Missing, extra or unverified routes leave the source on HOLD. The operator must still confirm that the inventory covers all users, shortcuts and scheduled jobs.

For a local completeness check run `python -I packs/review_migration.py PATH/packet.json --release PATH/REPLACEMENT` separately per source. Keep the directory outside Git. Supply source, revision (full commit), outside_writes (redacted observed scopes) and evidence (gate name to SHA-256). Each sibling file named for a gate in GATES must contain JSON with matching source, revision, gate, result PASS and a nonempty reference to the independently reviewed evidence. Missing or changed receipts yield HOLD. An observed outside write downgrades portability to CONDITIONAL. Empty observations leave portability UNVERIFIED. The tool checks packet consistency, released bytes and private recovery inputs. Review the underlying evidence independently. Even a complete packet can only yield ARCHIVE_CANDIDATE. It never grants approval or performs a repository action.

### Manual review on 2026-12-17

The focused suite passed 27 tests on Linux, including simulated cancellation. Windows CI exercises Cancel in the native Engram review dialog. Neither path invokes a vendor installer. Keep assisted launch disabled pending independent publisher admission and a disposable Windows installer trial. Keep repository decisions unchanged.

### Offline checks on 2026-12-18

Linux passed 176 app tests with two Windows skips. T038 exercises reviewed local npm archives, changed bytes and missing or conflicting lock metadata. T062 verifies that an already staged installer survives removal of its download cache and that a same-size replacement fails verification. These checks leave the manual installation boundary and the two assisted UI cases unchanged.

### Installer gate on 2026-12-18

The W0–W6 matrix reached 96/96 scoped passes. See [the Windows evidence and exclusions](README.md#installer-evidence-on-2026-12-18). Reproduce with `python -m pytest _sys/tests/unit/test_apps_handoff.py -k "one_use_review_ticket or windows_installer_cancel"` on Windows. Linux skips the native dialog. Keep production assisted launch gated on reviewed publisher identity, admission and a separate vendor trial. ContentFlow, PortaKit and local operator materials remain on HOLD.

### Installed file comparison on 2026-12-18

Use the [migration comparison](README.md#bring-an-existing-selection-into-engram) after installing and after transferring settings. The focused Linux rehearsal covers ContentFlow program bytes, Notepad++ settings and ComparePlus, extra plugin files, WinMerge scripts and Everything data. Synthetic fixtures preserve the legacy copy. A successful comparison covers only files in recognized source directories. Live launcher behavior, unknown directories, release adoption and private recovery remain independent HOLD criteria.

### PortaKit editor migration on 2026-12-19

The opt-in profile now preserves ComparePlus and JsonTools selections. Run `python -m pytest _sys/tests/unit/test_apps_store.py -k portakit_plugin` for the bundle and individual receipt cases. Changed and missing DLLs failed before receipt checks and now require review. Linux passed 190 app tests with three Windows skips.

A Linux rehearsal restored PortaKit from the recovery pack and called its recommended Notepad++ 8.7.5 install with three pinned vendor archives in a temporary root. A custom config.xml produced 270 matching files and one difference after the offline Engram profile apply. After approved settings import, compare matched all 271 files including both plugins. All 272 original files including the receipt retained their hashes and modification times. The rehearsal bypassed the Windows-only CLI lock and did not run vendor code. Live Windows use and replacement of upstream distribution remain open.

### Selection and rollback review on 2026-12-19

Linux passed 193 app tests with three skips and 126 standalone tests with two skips. The offline pair probe and both current wheel checks passed. All 96 scoped PASS rows reference existing test files. The Windows run for this revision is tracked in [PR 199](https://github.com/greatgc-flow/Engram/pull/199).

- Reproduced and fixed import JSON path disclosure and a missing plugin with matching remaining files. Inspect plugin REVIEW results separately from file counts.
- Reproduced profile rejection in the picker. Verified editing, provider dependency confirmation, save without apply, cancellation and input preservation.
- Reproduced an incomplete editor switch preview. Verified an offline 8.7.5 to 8.8.9 fixture and rollback with ComparePlus and a personal session. Vendor UI and plugin loading remain NOT_RUN.
- ContentFlow remains on HOLD. All 213 restored Git blobs matched the source manifest at 01bd1395. All 20 release files matched. The main catalog at 167d18cb still references both original downloads.
- PortaKit remains on HOLD. All 206 restored Git blobs matched the manifest at 3597bbc2. Issues 25, 27 and 36 remain open. Released launcher migration and historical recovery still require evidence.

These checks do not authorize signing, publication, migration of active clients or retirement.

### Windows vendor launch qualification

On GitHub-hosted Windows pull requests from `feat/app-manager-*`, the [live test](../../../_sys/tests/unit/test_apps_windows_live.py) acquires the pinned Notepad++, ComparePlus, JsonTools and Pandoc archives. It applies the plan offline in a disposable Korean path, checks Pandoc output and requires both managed DLL paths in the launched editor process. It closes only that process and verifies its managed files again. Local reproduction requires a disposable Windows desktop with development dependencies and network access. In cmd.exe use `set ENGRAM_LIVE_APPS=1` and run `python -m pytest _sys/tests/unit/test_apps_windows_live.py -v`. Leave the flag unset on normal workstations.

A passing launch shows module loading. Individual plugin commands and the host footprint require separate tests. Review the run for the exact SHA in [PR 199](https://github.com/greatgc-flow/Engram/pull/199). The separate generation test covers generated language and style XML during a plugin install, editor update and rollback. Unknown XML still requires review.

The migration rehearsal restores both public source trees in temporary storage. PortaKit receives a cache-only downloader for its recommended editor installation. ContentFlow installs Pandoc from the pinned ZIP using its own CLI. Compare source coverage after the settings transfer, check source hashes and modification times, then move the managed directory before launch. The Linux preparation trial matched 274 editor files and four Pandoc files with 280 unchanged source files. It simulated the Pandoc canary and omitted the Windows lock. Only a passing Windows live test covers the original lock, native canary and DLL mappings.

The initial extended Windows test at 016b0c6 started the relocated 8.7.5 editor twice, checked the saved style file and applied a pinned 8.8.9 archive offline. The [vendor checksum list](https://github.com/notepad-plus-plus/notepad-plus-plus/releases/download/v8.8.9/npp.8.8.9.checksums.sha256) supplies the test digest. Only the temporary catalog changes. The test starts the newer build without the two optional DLLs, edits the style file while closed, rolls back, checks the latest settings and original executable hashes, and starts the restored editor with both original DLLs. Check the exact Windows CI result before claiming this cycle. A Linux replay covers the file transitions only.

The preference regression covers both plugin INI files, invalidation after a source edit and exclusion of unknown DLLs. Save fresh plans after updating the preservation list.


### Stable catalog refresh on 2026-12-19

The current Windows test builds its initial catalog from the restored snapshots in temporary storage. It verifies migration at the historical pins before switching to the development defaults. The offline upgrade requests the editor and both plugins together, checks Pandoc 3.15, launches Notepad++ 8.9.9.1 with ComparePlus 3.0.0 and JsonTools 8.6, then verifies the rollback to the original editor and plugin DLLs. The recovery manifest still covers the exact historical ContentFlow tool catalog. The development pack and host use the newer Pandoc and Graphviz pins.

Checked 32 downloaded artifacts against their recorded hashes, including both fd ABIs, both yq formats, three full Python archives and three peer downloads. GitHub release digests, vendor metadata and package registry integrity fields supplied published values where available. The ExifTool and Graphviz ZIPs were hashed locally. Windows runtime defaults follow stable CPython, Node LTS and stable x64 packages. The latest Tesseract source tags lack a newer matching Windows installer. Keep 5.5.3 for the existing handoff. The b5907 CPU asset corresponds to whisper.cpp 1.9.6. The old PortaKit jq record is a migration reference. Its active core owner uses jq 1.8.2.

Development defaults do not replace user overrides. Regenerate saved plans and repopulate offline caches. Pip and npm project maintenance remains manual. No signed release, recovery snapshot or existing user installation changes in this refresh.

The first updated Windows run at f8263b5 reached rollback after running both versions. The previous ZIP shipped contextMenu.xml. The newer editor [creates the file on first use](https://github.com/notepad-plus-plus/notepad-plus-plus/blob/v8.9.9.1/PowerEditor/src/Parameters.cpp). The generated preferences regression reproduces the untracked file refusal. Preserve this exact file through the existing settings path and keep the unknown XML guard.

The separate [restricted Windows dependency check](https://github.com/greatgc-flow/Engram/actions/runs/50453743965/job/155677550379) passed on c44402f with CPython 3.14.11, MarkupSafe 3.0.4 and Hindsight API Slim 1.3.3. All 197 wheels installed offline. Pip check, four native imports and help passed with an unchanged sampled footprint. Database and round-trip checks remain NOT_RUN.

### Local AI storage rehearsal on 2026-12-19

The [standard-user Windows run](https://github.com/greatgc-flow/Engram/actions/runs/50457552113/job/155689409275) at 9590954 installed the 197 dependency wheels and a separate pinned pg0-embedded 0.18.1 wheel. Hindsight 1.3.3 migrated PostgreSQL 18.7 with pgvector 0.8.7 to revision 987888d4c7fa. The read-only vector query and logical restore into another database passed. The sampled host footprint was unchanged.

The subsequent [bank probe](../../../packs/ai/README.md#disposable-storage-and-bank-recovery) passed on Linux x64 CPython 3.14.11. Engine initialization rejected the old reranker setting. RRF worked with chunk retention, a mock LLM and fixed embeddings. Memory recall and Knowledge Bank passage lookup passed before and after restore. Use the storage receipt from the current Windows provider job for native coverage. Same-cluster recovery reuses roles. Real model accuracy, service operation, production role isolation and independent host recovery remain open. Keep source retirement on hold.

### Fresh-cluster recovery on 2026-12-19

The [previous Windows storage proof](https://github.com/greatgc-flow/Engram/actions/runs/50457870495/job/155690412612) at a14d69f passed both bank reads in one cluster. Requiring distinct PostgreSQL system identifiers exposed that limitation. The [revised rehearsal](../../../packs/ai/README.md#disposable-storage-and-bank-recovery) passed on Linux x64 CPython 3.14.11 with PostgreSQL 18.7, pgvector 0.8.7 and revision 987888d4c7fa. The source cluster and interpreter were gone before the restore. Recreated roles, a fresh login password, vector ordering and both Hindsight bank reads passed.

The application login cannot create databases or roles. Migration needed CREATE on the database for schema initialization. Removing CREATE on the public schema also prevented provider index creation. Keep only schema-level CREATE after migration and verify the restricted login in both phases. Windows CI requires both new storage checks. Cross-host recovery and production qualification remain open.

### Offline pack transition on 2026-12-19

The single-pack patch command at 2d018e7f accepts a local ZIP or a verified cache entry. It checks the current signed catalog, keeps preview and cancellation read-only and uses the existing journal for a compatible patch. A missing archive in the offline app plan now points to this command. The unscoped updater can check other owners online.

Local verification passed for all three catalog signatures and the referenced release ZIP hashes. The focused Linux run passed 295 tests and 19 subtests with 31 skips. The [Windows recovery rehearsal](../../../tools/feasibility/windows_pack_recovery.py) requires full Git history, the pinned offline Python cache and a disposable Windows folder. It checks actual historical catalogs and recovered Lite packages. It exercises 0.1.0 refusal, verification, removal and reinstall separately from the 0.2.0 patch, checks a retained data file and verifies the sibling AI registry entry and launch. Consult the Windows CI step for the tested revision. The parent process rejects network connections. This does not certify machine-wide network isolation.

The two published download URLs still require ContentFlow. A user with an old client and no ZIP still needs a released transition or a supported recovery route. No change to signed metadata or retirement status.

### PortaKit archive and comparison rehearsal on 2026-12-19

The managed 7zip generation now exposes the full CLI as `engram apps run 7z` and `engram apps path 7z`. The file manager remains the primary executable. Local tests covered relocation, argument forwarding, exit status and changed binary refusal. Both generations of 7zr, 7-Zip and WinMerge matched their six pinned hashes. A Linux file rehearsal with simulated Windows locking matched all 329 WinMerge 2.16.46 source files and preserved WinMerge.ini through the 2.16.60.2 update.

Run `test_windows_portakit_archive_and_compare` in the [Windows vendor suite](../../../_sys/tests/unit/test_apps_windows_live.py) on a disposable runner. The test stages pinned vendor assets, runs the restored PortaKit installer offline and compares its files to Engram. It moves the source folders aside, relocates Engram to a Korean path, and tests ZIP creation and both identical and different WinMerge text cases before and after updating. The updated full CLI must work with 7zr detached. This does not exercise the file manager GUI, Office automation, shell registration or actual user shortcuts. Released-client coverage and history preservation remain open.

### PortaKit selection and issue review on 2026-12-19

The inventory regression compares the restored toolsets.json to every Engram selection. Twelve profiles and six aliases already matched by membership. The ten named categories now resolve through the same planner, including four empty groups. The only additional dependency is the external Windows PowerShell check for Aegis. The resolver orders 7zr before full 7-Zip when installation needs it.

| Open discussion | Engineering disposition | Remaining evidence |
|---|---|---|
| [25](https://github.com/greatgc-flow/portakit/issues/25) · 34 comments | Keep research and industrial candidates out of automatic installation. Preserve the original research material. | Separate admission decisions for candidates. |
| [27](https://github.com/greatgc-flow/portakit/issues/27) · 20 comments | The keyboard picker filters by route or kit, supports individual selection and clears pending selections across filters with `none`. The recovered personal-kit GUI remains separate. | Compare deployed custom roots and saved selections before replacing launchers. |
| [36](https://github.com/greatgc-flow/portakit/issues/36) · 10 comments | Support explicit ComparePlus and JsonTools selections and preserve approved preferences. | Review additional plugins separately and confirm the operator's installed set. |

These links and counts are a review index. They do not preserve the discussions or establish released-client coverage. No source issue was closed.

### PortaKit personal selections on 2026-12-20

The v1 and v2 tests in test_apps_store.py cover pin changes, optional plugins, offline cache misses, pending prerequisites and overlapping classifications. The recovered picker model generated a synthetic full inventory on Linux with a Windows module stub. Of 158 choices, 20 tools and two optional plugins were eligible. Eight matched the current version and hash and 14 changed. The other 109 research choices and 27 OS built-ins stayed out. No private kit was used.

Run `test_windows_portakit_personal_kit` on disposable Windows for the native create, read and import path. Compare the selected IDs to the actual locks and both eligible plugin IDs. This covers saved intent only. For issue 27, compare the deployed custom root separately, verify the new command paths after relocation and retain old launchers until users have tested their replacements. The retirement hold remains.

### Update recovery and launcher review on 2026-12-20

The first Windows run of 84ddef2 rolled back unexpectedly. Its journal did not identify the failure stage. The same commit passed on retry. A separate injected failure reproduced an independent defect. If both completion and rollback progress writes failed, the core helper could leave replacement files active. The regression now checks original bytes, removal of new files and unchanged settings. Retry only journal I/O exceptions twice, then proceed with restoration even if the rollback progress marker cannot be written. An unavailable final journal still requires manual inspection. The upgrade harness reports the phase and numeric error code without printing exception text. These tests do not establish the original incident's cause.

For saved PortaKit choices, compare the verified active targets after relocation, update and rollback. The Windows archive rehearsal creates a personal kit using the original CLI and checks both versions after removing access to the old roots. A current target does not establish that deployed shortcuts already point to it. Keep the launcher migration hold.

### Selective editor reinstall on 2026-12-20

Run `test_T100_select_settings_without_copying_session` and `test_windows_vendor_launch` on a disposable Windows runner. The former rejects stale scope, unsupported paths and missing selections. The latter prepares the production embedded Python ZIP and reviewed app payloads before running the public launcher in offline mode. Two empty roots exercise direct selection and a saved PortaKit profile. A missing cache must leave no active installation.

At c581cd8 the first editor launch rewrote the XML declaration, line endings and model dates. Compare the exact style file before launching. After two starts verify the default text color, loaded ComparePlus DLL, absence of the unselected JsonTools DLL and exclusion of the old session. Compare the copied legacy tree and sample document by hash and modification time. This exercise uses a custom test root and does not certify a released client or machine-wide network isolation.

T100 passed both targeted tests in the [Windows run at 56f568a](https://github.com/greatgc-flow/Engram/actions/runs/50602180935/job/156139437735). The direct selection kept the default text color and the kit route retained 1256AB after each launch. The source inventory matched after both routes. That job subsequently timed out during a separate pack copy and rollback test. Use the latest PR checks for the complete regression result. T098 and T099 still require release and isolation evidence.

### Reversible Windows caller switch on 2026-12-20

[Windows CI at 6fbf1b6](https://github.com/greatgc-flow/Engram/actions/runs/50604979481/job/156148165045) passed the following checks with two disposable installations. Reproduce with `test_windows_vendor_launch` and `test_T103_failed_run_does_not_switch_or_overwrite_edits`. Follow the [manual procedure](README.md#switching-shortcuts-and-scripts) for a real transition.

- T102. Record and copy the two original callers, then redirect a temporary Windows shortcut and batch job to the new launcher. Confirm the visible editor process path and selected text color. Check the converter path, version and HTML output using a relative document name with spaces. Apply the approved offline Pandoc 3.14 to 3.15 update through the public launcher. Check both callers again and compare their bytes and timestamps.
- T103. With separate document folders, save a new edit and make the active converter unavailable. The batch call exits 4 without switching to the retained generation. After the writers exit, preserve the edit outside both installations and verify its hash before restoring the original callers. Start the previous editor and convert the original document again. Confirm the new document, rescue copy and prior document retain their respective contents.

The batch file represents a scripted job. No task was registered. No deployed user's shortcuts, private stores or schedules were inspected or changed. These tests do not cover database downgrades or released-client inventory. Retain T104 and the individual source holds.

### Independent distribution review on 2026-12-21

- The published [3.13.2 portable ZIP](https://github.com/greatgc-flow/Engram/releases/tag/v3.13.2) matched the release digest `a6e578d45af36a7bcdc822f4ce3654dc559c477f1012f496e3ab601527cb4ac7`. Its catalog, signature and trust files matched the pilot baseline. Both main and the ZIP still point to ContentFlow twice. The legacy rehearsal now verifies the actual ZIP before extraction and uses its own defaults and verifier. A working launcher interpreter and managed 3.12 remain prerequisites. Publication and support reconciliation are outstanding.
- ContentFlow at 01bd1395 had 132 reachable commits, one branch and four tags. PortaKit at 3597bbc2 had 210 reachable commits, one branch and nine tags. From each bare clone, repeat `git clone --bare --no-local SOURCE COPY`, compare `git show-ref --heads --tags` byte for byte, then run `git fsck --full` and `git rev-list --all --count` in the copy. Both comparisons and integrity checks passed. These temporary copies do not cover durable retention, issues, pull requests or CI history. PortaKit issues 25, 27 and 36 were open. Both sources remain on HOLD. Independent operator recovery remains NOT_RUN.
- Rechecked the 52 catalog identities against publisher releases, registries, vendor pages or immutable references. ExifTool 13.69 passed the Windows portable ZIP integrity, tree and module version checks. SHA-256 was measured locally. Tesseract 5.5.6 has a Windows installer matching its published hash, but [WinGet](https://github.com/microsoft/winget-pkgs/tree/master/manifests/t/tesseract-ocr/tesseract) still supplied 5.5.3. Keep that handoff until matching installer evidence exists. Retain manual pip/npm updates and existing user overrides. Regenerate saved plans and refresh the ExifTool cache.
- All 11 runtime and development requirement rows and the shared setuptools build pin matched registry versions. Of 198 provider pins, 176 matched, 14 had newer stable metadata and eight OpenTelemetry prerelease pins had no stable replacement established. With the other pins held fixed, resolve the 14 candidates for Windows x64 CPython 3.14 using binary wheels only. The 198-package solution advanced croniter to 8.0.1, hyperframe to 6.2.0, soupsieve to 4.1.6 and starlette to 1.11.2. Rechecked the four wheel hashes offline. Keep the other ten constrained versions. The first Windows provider run rejected stale aggregate lock hashes. Both independent checks now pin the revised lock. Recheck the Windows provider result before relying on the updated environment.
- Reproduce the scoped score with `100 * PASS rows / all rows` in acceptance.csv. Count each unique case once and include NOT_RUN in the denominator. This gives 99/104 or 95.19%. W7 alone is 3/8. Require every applicable release and recovery gate independently. Target December 29 for engineering and early to mid-January 2027 for retirement review subject to approvals and evidence.

### Compatible pin review on 2026-12-22

Rechecked the 52 app identities, 11 runtime and development requirement rows, shared build pin and 198 Windows provider pins. The release and main baseline remain 3.13.2 and 167d18cb. Both signed sources still depend on ContentFlow. The public source heads remain 01bd1395 and 3597bbc2. PortaKit issues 25, 27 and 36 remain open.

- ComparePlus 3.1.0 and Miller 6.25.0 matched published ZIP hashes. Claude Code 2.1.354 matched the registry SHA-512 and package metadata. Keep npm and pip updates manual.
- The [WinGet manifest](https://github.com/microsoft/winget-pkgs/tree/master/manifests/t/tesseract-ocr/tesseract/5.5.6) now covers Tesseract 5.5.6. The installer matched the vendor and WinGet SHA-256 and measured 20,531,742 bytes. Keep the machine installer separate from portable state. No installer was launched. Regenerate saved plans and refill selected caches.
- Resolve the Windows x64 Python 3.14 wheel set with Hindsight API Slim 1.4.0 fixed before selecting transitive versions. Unrestricted resolution proposed a downgrade to 1.3.0. Twelve wheels changed including the primary package. The lock still contains 197 wheels plus the separate database wheel. All twelve changed wheels passed offline hash verification. Eight OpenTelemetry prerelease pins remain constrained. Check the provider workflow for actual imports and fresh-cluster recovery. This does not establish cross-host restoration of private data.

### Python maintenance regression on 2026-12-22

The released client recovered after closing the process using its venv and restoring
the missing bootstrap file. Treat these as separate checks. See the [recovery guide](../../env_resilience_guide.md#python-version-updates).
The swap suite covers missing online and offline bootstrap files, an unexpected
digest, missing staged modules and PID reporting without local paths. The online
download was verified separately in a disposable directory. This evidence does
not qualify a complete disconnected distribution or release T097 through T099.

The [first hosted run](https://github.com/greatgc-flow/Engram/actions/runs/51033178730/job/157562166085)
could not connect to the Docker engine before guest creation. The hosted Windows
entry point now starts a stopped Docker service and checks the engine before
preparing media. Failure still aborts the disconnected drill without host fallback.
Developer and self-hosted environments retain control of their own services.

### Windows dependency review on 2026-12-23

Use `pip index versions NAME --python-version 3.14 --implementation cp --platform win_amd64 --abi cp314 --only-binary :all:` for each requirement, shared build pin and provider package. Hypothesis moved to 6.177.3. The remaining ten runtime and development rows and setuptools matched. The database wheel remains at 0.18.1.

Of 197 Hindsight pins, 177 matched the stable wheel index and twelve had newer versions. Eight OpenTelemetry prerelease rows had no confirmed stable replacement. Hold all other versions fixed, unpin the twelve and run `uv pip compile --python-version 3.14 --python-platform windows --only-binary :all:`. The unconstrained primary fell to 1.3.0. Set `hindsight-api-slim==1.4.1` and resolve again. The resulting 197-wheel set also advances claude-agent-sdk to 0.2.202 and both fastmcp packages to 3.4.17. All four changed wheels passed offline pip hash verification. Check the Windows provider job for runtime results. The SDK is separate from the manually managed Claude CLI.

A later index pass on December 23 found 18 newer stable candidates among the 197 Hindsight rows. Keep the other pins exact and set each candidate's lower bound to its current version. Repeat the Windows compile above. This avoids downgrading FastMCP and LiteLLM or introducing mcp-types. The 197-wheel solution advances anthropic, boto3, botocore, claude-agent-sdk, cyclopts, litellm, openai and pygments. All eight changed Windows wheels passed offline pip verification with --no-index and --require-hashes. Ten newer versions remain outside that solution and eight OpenTelemetry stable replacements remain NOT_RUN. All 11 requirement rows, setuptools and pg0-embedded matched. This validation lock leaves the user-managed CLI installations unchanged.

Rechecked the 52 app identities against their owners or immutable payloads. Oh My Posh 33.4.4 matched the GitHub SHA-256, Claude Code 2.1.355 matched npm integrity and package metadata, and agy 1.6.2 matched the Windows updater SHA-512. These are fresh defaults. Keep user overrides and manual CLI updates. Regenerate saved plans before approval. ExifTool 13.70 had no matching Windows ZIP on the reviewed provider page. LibreOffice 26.8.4 had no matching WinGet x64 record. Retain 13.69 and the separate 26.8.3 installer handoff pending verification. The older jq import record remains separate from the current host pin.

The online 3.12 install probe at 0fe0e9d returned an HTTP error without a status code after unit tests passed. The original cause is unknown. Publisher metadata reads now report the numeric status and retry the same request once after one second for HTTP 502, 503 or 504 without Retry-After. Honor explicit delays by stopping. Keep quota and permission failures visible. Offline installation never uses this retry.

### Windows archive correction on 2026-12-23

The 13.69 vendor download intermittently refused clean setup. The [official Windows download](https://exiftool.org/) supplies 13.70 in a different layout. Both the project download and mirror returned 11,304,102 bytes matching the [published SHA-256](https://exiftool.org/checksums.txt). Strip one directory and rename the interactive launcher to ExifTool.exe alongside exiftool_files. Keep the manual update policy and the checksum gate. Refresh the portable cache and regenerate pending plans. Earlier local overrides remain untouched.

### Windows dependency review on 2026-12-25

Repeat the December 23 stable wheel query for the 11 requirement rows, shared setuptools pin, database wheel and 197 Hindsight packages. Use CPython 3.15 and cp315 for the 15 bootstrap rows. All bootstrap pins matched. Advance the test dependency Hypothesis to 6.178.0. Of the 197 provider rows, 173 matched and 16 had newer candidates. Stable replacements for eight OpenTelemetry prereleases remain NOT_RUN.

For a fresh resolution, remove hashes in a temporary input and change only those 16 exact constraints to lower bounds at the recorded versions. Run `uv pip compile --python-version 3.14 --python-platform windows --only-binary :all:` with a new output path. Keep the same 197 names and reject downgrades. Six wheels advanced (boto3, botocore, claude-agent-sdk, httpcore2, httpx2 and regex). Check the selected filenames and SHA-256 against PyPI, then repeat pip download offline with `--no-index --find-links WHEELS --require-hashes --no-deps` for the six changed rows. Both checks passed. Ten newer candidates remained outside this solution.

The standalone pack boundary test caught the previous digest in the Windows probe after the six-wheel refresh. Keep the reviewed SHA-256 in `packs/ai/validation/probe_windows.py`. Run `python -m pytest _sys/tests/unit/test_apps_sources.py -k T084` to check the exact bytes and reject a modified copy without downloading any wheels. The standalone suite calls the same verifier. From packs/contentflow, set PYTHONPATH to the parent packs directory and run `python -m pytest tests`.

Checked 50 tool or payload records against upstream metadata or recorded hashes. Compared both in-tree Lite versions with the signed catalog. Claude Code 2.1.358 and Codex 0.180.0 matched npm integrity for the launchers and Windows x64 packages. Verified the native executable paths. The agy 1.6.4 Windows binary matched the updater SHA-512. ExifTool 13.71 matched the vendor checksum and ZIP layout. Keep manual updates and local overrides. The latest whisper.cpp tag v1.9.6 lacked the required Windows ZIP. Retain the existing archive pending compatible replacement evidence.

The LibreOffice 26.8.4 x64 MSI matched the [WinGet 26.8.4.1 manifest](https://github.com/microsoft/winget-pkgs/tree/master/manifests/t/TheDocumentFoundation/LibreOffice/26.8.4.1) and measured 376,360,960 bytes. Keep system staging separate. Installer execution and publisher qualification remain NOT_RUN. Regenerate saved plans before staging.

[Disconnected Windows](https://github.com/greatgc-flow/Engram/actions/runs/51643521772/job/159631764471) on 46747a0 refused missing distlib and missing setuptools separately, then restored 11 package versions and retained the editable source binding. Signed independent delivery, private cross-host restore and released rescue coverage remain NOT_RUN.

### Dependency and source replay on 2026-12-27

Repeat the December 25 wheel review across 225 rows. Update Hypothesis to 6.179.0. The other 27 build, test, runtime, database and bootstrap rows matched. Among 197 provider rows, 168 matched, 21 had newer stable candidates and eight OpenTelemetry stable replacements remain NOT_RUN. Resolve the 21 with the same lower-bound procedure. Eleven upgraded without changing the package set. Verify the exact Windows wheel filenames, non-yanked status and SHA-256 against PyPI, then replay those eleven with local wheels, hash checking and no index. Both checks passed. PyPI published the regex 2026.12.28 wheel on December 26 UTC. Keep the other ten constraints pending a compatible resolution.

Recheck the 52 catalog entries against publisher metadata, pinned payload hashes or the two in-tree Lite versions. Match the latest GitHub asset digests and AMD64 PE headers for fzf 0.77.0 and Oh My Posh 33.6.1. The fzf ZIP passed CRC and executable path checks. Native launch of these two builds remains NOT_RUN. Keep whisper.cpp b5907 because v1.9.6 still lacks the Windows ZIP. Preserve the manual owners. Regenerate saved plans after a pin change.

Repeat the December 23 history replay in temporary directories. ContentFlow matched 132 commits and 23 advertised refs. PortaKit matched 966 commits and 151 refs. Both public source trees and 20 release files matched. Engram v3.13.2 remains the latest public release and main still uses both ContentFlow download URLs. Durable independent recovery, deployed caller coverage and private cross-host recovery remain unverified. All three sources remain on HOLD.
