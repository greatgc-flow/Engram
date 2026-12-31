# Changelog

All notable changes to Engram are documented here.
The format follows Keep a Changelog. Versions follow Semantic Versioning.
Historical entries are reconstructed from git commits and merged PR titles.

## [3.13.3] - Unreleased

### Added

- `engram apps inventory` reports installed components, environment package counts, ownership evidence and coverage limits in text or JSON. It can scan multiple installations and save an explicitly requested local report.
- `engram apps environment` previews wheel-only pip takeover and package changes, including manual installs and upgrades, from the default HTTPS index or reviewed local wheels. It shows the package changes and apply command, keeps approval evidence beside the plan, and resolves paths from the caller's folder. Base caches and user data stay outside runtime seals. Doctor gives one rebuild preview command per affected embedded environment.
- Added a shared file exchange for package adapters. It stages and journals changes, verifies the exchanged files before revision publication, and routes interrupted exchanges to `engram repair --rollback` before virtual environment checks.
- Reserved `engram apps environment preview main` for the installation's virtualenv. Takeover records matching wheels or exact installed bytes. Approved plans add, update, remove and undo packages at the existing venv path.

### Changed

- Local pre-release candidate for guarded in-place core update verification. The read-only preflight checks the target and seals a plan for recheck. The offline continuity gate verifies the candidate using its declared version.

### Fixed

- Embedded environment rebuilds require approval, keep the active selection and carry forward hand-installed packages with usable wheels. Rollback previews match the packages removed on apply. Adoption lists removed entry points for approval, cleanup preserves the only retained copy of a package version in a leftover generation, and printed approvals accept paths with spaces in Command Prompt and PowerShell.
- Managed Python environments stay usable after ordinary imports and local file additions. Package changes preserve previously installed packages and extras, and rollback can rebuild a damaged retained full runtime from its verified base. Environment listings include preview sizes and support explicit preview cleanup.
- Core-only updates leave unrelated setup, app, and virtual environment directories untouched.
- Core updates keep the previous launcher in the update backup folder and restore it from there on rollback.
- Environment diagnostics allow an empty legacy venv folder when the install record has no venv evidence, and report a missing recorded interpreter or a linked venv path as an error.

## [3.13.2] - 2026-12-03

### Changed

- `engram update` and `engram update --check` include patch updates for registered extra Python series, using the same planner as `--only python-versions`. Each series applies as its own transaction before core and tool apply; a failed series does not undo the others. Offline, a missing cached archive is listed under "Not checked". `--without-python-versions` skips them.

## [3.13.1] - 2026-12-03

### Added

- ContentFlow Lite 0.2.1 with AI Lite 0.1.0, signed catalog sequence 3. ContentFlow 0.2.1 ships the refreshed tool catalog (whisper.cpp 1.9.6, build b5907, and current tessdata). An installed ContentFlow Lite 0.2.0 updates to 0.2.1 as a compatible patch through `engram update`. The catalog retains the historical manifests for installed ContentFlow Lite 0.1.0 and 0.2.0.

### Changed

- Validated runtime defaults refreshed: Node.js 26.14.0 and VS Code 1.149.0 (the refresh workflow change from #194, re-applied on a branch that runs CI).
- Python dependencies: filelock 4.3.2 and virtualenv 21.15.14 for fresh provisioning, hypothesis 6.170.27 for development.

## [3.13.0] - 2026-12-03

### Added

- ContentFlow Lite 0.2.0 and AI Lite 0.1.0, signed catalog sequence 2. The catalog pins the current pack archives and their GitHub release download URLs and retains the historical manifest for installed ContentFlow Lite 0.1.0.
- Production pack catalog signing tooling generates keys, builds catalogs and self-verifies signatures. `tools/release/pack_catalog.py sign --passin-env NAME` reads the signing passphrase from an environment variable (#187).
- `engram pack list`, `engram pack install` and `engram pack remove` manage optional Lite packs. First install verifies a ZIP from the signed catalog URL or a local ZIP supplied with `--from PATH` (#188).
- Production pack trust uses the `pack-primary-2026` signing key and a static OpenSSL 3.5.10 verifier built from source in CI (`_sys/core/pack-verifier/openssl.exe`). The portable ZIP includes the verifier's Apache-2.0 license at `_sys/core/licenses/OpenSSL-LICENSE.txt` (#190).

### Changed

- Pack install preview shows the selected managed Python or the verified, pinned offline Python archive it would use. Preview and confirmed install report how to satisfy a missing Python prerequisite before acquiring the pack ZIP (ENG-1).
- `engram update --check` and `engram pack install contentflow` report `MIGRATION_REQUIRED` when migrating ContentFlow Lite 0.1.0 to 0.2.0. While 0.1.0 is still installed, download the candidate ZIP from the catalog URL shown in the guidance and run `engram pack install contentflow --verify-only --from PATH`. After verification succeeds, close ContentFlow and run `engram pack remove contentflow`, then run `engram pack install contentflow --from PATH` with the same ZIP. This migration retains workspace data (ENG-2).

## [3.12.0] - 2026-12-01

### Added

- `engram python` manages extra Windows x64 Python builds alongside the managed runtime: `list`, `where`, `doctor`, `run`, `use`, `install`, `update`, `pin`/`unpin`, `rebind` and `rollback-app`. Builds are verified before publication, recorded in a journaled registry, and exact builds stay available to the apps and projects that pin them (#145, #146, #149-#158, #162-#169).
- `engram update --only python-versions` patches the registered extra series. Retained builds, live process references and explicit backups protect builds that are still in use (#160, #163, #165).
- Offline recovery packs restore exact interpreter archives, wheels and registry metadata on another volume or a replacement installation (#155, #156, #157, #162, #164, #167).
- Unscoped `engram update` covers managed app packs (ContentFlow and the Local AI pack) when a verified core-shipped signed catalog is present. It verifies installed programs and offline release archives, applies same-minor patches and restores changed programs, one journal per pack. An interrupted pack change finishes or rolls back through `engram update` or `engram repair`. `--without-pack` skips the scope. This release ships no production pack catalog, so installs with pack state report the scope under "Not checked" (#176, #179-#182).

### Changed

- Engram uninstall preserves managed Python lifecycle assets and refuses while package recovery state exists. Core updates coordinate with the runtime lifecycle lock (#170, #171).
- Release inputs exclude installed Python generations, managed venvs and local AI data (#168).
- Command help clarifies scopes and Python actions (#178).
- Validated runtime defaults refreshed: VS Code 1.148.0 (#184).
- Python dependencies: filelock 4.3.1, virtualenv 21.15.13 and hypothesis 6.170.17 (#148).
- Links to the deleted PeerHub `docs/HANDOFF.md` now point to the PeerHub README.
- Validated runtime defaults refreshed: Node.js 26.13.1 and VS Code 1.146.0 (the bot PR's change, re-applied on a branch that runs CI).
- ExifTool 13.64 (manual pin; SHA-256 of the oliverbetz.de 64-bit zip recomputed by hand, `ExifTool.exe -ver` prints 13.64).
- Baseline packages for fresh provisioning: filelock 4.2.10, pydantic 2.14.3 and virtualenv 21.15.6 (repair keeps its existing package policy; #132).
- Release tooling only: the weekly and manual sandbox gate now upgrades from the release before the checkout's version, so the scheduled run on `main` no longer HOLDs at `upgrade-gate` every week (#133).

### Fixed

- Python bootstrap works from PowerShell 7 on Windows, including GitHub Actions runners. Failed ZIP extraction clears the archive and its checksum record (#140).

## [3.11.13] - 2026-11-13

### Fixed

- A hidden double-click launch that fails unexpectedly (for example when `BASE_DIR_WORKSPACE` points at a folder that no longer exists, such as an unplugged drive) now writes `[Error] Launch failed: <type>: <message>` to `start_*.log` before exiting, as the docs promise; before, the log held only the start lines and nothing opened. Found by the shipped-release review of v3.11.12 (cc.fable).

## [3.11.12] - 2026-11-13

### Changed

- Double-clicking `Engram.exe` no longer leaves a console window: when the wrapper owns its console alone, has no arguments and the managed Python exists, it relaunches `engram.cmd` hidden (`cmd.exe /d /s /c`, CreateNoWindow) with `ENGRAM_HIDDEN_LAUNCH=1` and exits, so the console window or Windows Terminal tab closes. The hidden launcher prints nothing, never opens the `cmd /k` sandbox shell, consumes the marker before starting VS Code and exits at once; nothing Engram-owned outlives VS Code. The first run (no managed Python yet) keeps the console so the setup prompt is answerable. Running `engram` from a terminal is unchanged (sandbox shell included). There is deliberately no job object: VS Code ends its own helpers; there is no cleanup guarantee for arbitrary VS Code descendants.
- VS Code output no longer prints in the terminal: it is appended to `vscode.log` next to `start_*.log` (falls back to discarding it when the log is locked); `engram tidy` keeps a `vscode.log` that VS Code holds open. If a double-click opens nothing and no new log appears, run `engram` in a terminal to see the error.
- Verified on Windows 11 with a stub `engram.cmd`: classic console host and Windows Terminal both close the launch window, a second double-click works, the first-run case stays visible at its prompt, and no launcher, shell or Python process remains. The rebuilt `Engram.exe` is unsigned. Design scored 100 unanimously (cx.deepthink, ag.deepthink, five rounds); reviews cc.fable and ag.deepthink 100.

## [3.11.11] - 2026-11-13

### Changed

- A Python minor update blocked by package compatibility now guides the user: after the blocker line the warning explains in one sentence that the new Python is fine but the installed package versions could not be carried over, then lists the next commands in order (`engram update -o packages -y`, `engram update -o python --latest --refresh --check`, and only if that check passes `engram update -o python --latest -y` and `engram doctor`); `--force` is never suggested. An advisory blocker kind (no wheel for the target, requires a different Python, dependency conflict, network or index, resolver failure, or unknown for ambiguous output) is derived from pip's output and never changes the blocked decision. `--check --json` adds `blocker`, `kind`, `advice` and `next_commands`, all sanitized. Staged restore, `pip check` and offline gates are unchanged (#125).

## [3.11.10] - 2026-11-11

### Changed

- Python minor updates that cannot resolve the installed packages now name the blocker: the warning keeps `no compatible dependency set` and adds the failing requirement or dependency conflict pip reported (for example `No matching distribution found for pywinpty==3.0.2`), in both the update readiness check and the staged-interpreter restore preflight. Terminal control sequences and URL credentials, queries and fragments are removed and the text stays bounded. `engram update --help` and the CLI reference give the recovery order: update the baseline packages, re-check the target, then apply Python and run `engram doctor` (#121).
- Default runtimes (validated by the refresh-runtimes workflow): Git 2.56.1.windows.1, VS Code 1.145.3 and PowerShell 7.7.0; Python 3.15.2 and Node.js 26.13.0 were already current (#122).
- Post-release closure: new `winget_channel` release policy (`active` | `paused`, default `active`). The WinGet channel is paused by owner decision (#119); a candidate whose published digests and attestation verify is CLOSED with WinGet recorded as `paused (owner policy)` instead of OPEN_PENDING/DRIFT. Set `"winget_channel": "active"` to re-activate.

## [3.11.9] - 2026-11-09

### Changed

- `engram snapshots restore NAME --apply` is refused with exit 14 while an operation journal is open (#112); finish or undo the interrupted operation first (`engram repair --resume` or `--rollback`). `list`, `show`, `pin`, `unpin` and the restore preview stay available. The previous behaviour could move back a still-pending backup that `repair --rollback` needs.

## [3.11.8] - 2026-11-09

### Changed

- Default VS Code 1.145.2 (validated by the refresh-runtimes workflow; Python 3.15.2, Node.js 26.13.0, Git 2.56.0.windows.4 and PowerShell 7.6.9 were already current).
- `engram repair` / `engram relocate` reject `--dry-run` together with `--resume` or `--rollback` (exit 2) instead of executing recovery despite `--dry-run`; recovery always executes directly.
- Option abbreviations (for example `--j` for `--json`) are rejected with exit 2 on `update`, `repair`, `relocate`, `tidy` and `isolation`.
- `engram open PATH` exits 1 when VS Code is missing (previously a warning with exit 0); a VS Code launch failure also exits 1 with an `[Error]` line instead of a traceback.
- `engram snapshots list` rejects surplus operands (exit 2) before scanning the registry.
- Runner and recovery hand-off notices, the "Engram is not set up" error, the other `dispatch.bat` `[Error]` lines and config-load warnings go to stderr, so `--json` output on stdout stays parseable.
- The `engram update` notice no longer claims the core update finishes when the terminal/VS Code closes; the helper waits for the updater process itself to exit.
- Help: "Engram is not set up" (exit 1) is stated once as a rule for every command instead of per verb; exit 1 causes added for `open`, `tidy`, `reset`; `engram help` Safety model rewritten; `isolation` listed under Health & repair in README and the CLI reference.
- Docs consolidated (one fact, one place): maintainer handoff split into current state plus `docs/history/handoff-2026-10.md`; README, CONVENTION, CONTRIBUTING and the guides de-duplicated and corrected.

### Removed

- Undocumented `tidy --base-dir` / `--sys-dir` options.

### Maintainers

- Sandbox test results write to `_sys/data/test-results/` (gitignored) instead of the legacy `_archive/` marker directory.

## [3.11.7] - 2026-11-01

### Changed

- Shipped runtime defaults now pin SHA-256 digests for the 8 GitHub-release tools that had none (ripgrep, bat, fd, delta, fzf, jq, gh, oh-my-posh), so downloads are verified before install (#100).

### Fixed

- The same 8 tools now declare an asset pattern, so update discovery can read the new release digest; without it `engram update --check` failed as soon as upstream was newer than a pinned version (found by the release clean-room gate; v3.11.6 was tagged but never published).

## [3.11.6] - YANKED

- Tagged but never published: the release clean-room gate held it. Its fixes ship in 3.11.7.

## [3.11.5] - 2026-11-01

### Fixed

- `engram.cmd` honors an absolute `ENGRAM_SYS_DIR` instead of prefixing the portable root a second time (#98).
- Update discovery checks the discoverer signature before calling it and never retries an internal `TypeError` with altered options (#93).
- Dispatcher paths follow the physical system directory even when `paths.sys` is configured; explicit external child paths remain unchanged (#95).

### Changed

- Shipped runtime defaults: pywinpty 3.1.1 and virtualenv 21.15.0 (Dependabot #87).

## [3.11.4] - 2026-10-31

### Fixed

- Every successful Engram core discovery cache hit now prints one quiet
  `Core discovery: cached (<UTC check time or unknown>)` notice with the
  `engram update --refresh` command, including when already up to date.
  This replaces the old hard-coded "up to 4 h old" hint; cache behavior is unchanged.

## [3.11.3] - 2026-10-30

### Changed

- Refreshed runtime defaults: Python 3.15.2, Node.js 26.13.0, Git
  2.56.0.windows.4, VS Code 1.144.0, and PowerShell 7.6.9.

### Fixed

- The weekly runtime-defaults refresh workflow no longer fails when the hosted
  runner has a different Python 3.15 patch preinstalled.

## [3.11.2] - 2026-10-25

### Fixed

- Corrected the layout migration command in the update advisory, README, and
  3.11.0 notes to `_sys\core\dispatch.bat migrate-layout`.

## [3.11.1] - 2026-10-25

### Added

- `engram update` advises when shipped default tools are not in the effective
  live declaration, with the explicit commands to adopt them. The advisory is
  suppressed with `--only` and leaves declarations and update proposals unchanged.

## [3.11.0] - 2026-10-25

### Added

- Managed ExifTool 13.59, yq 4.54.1, sd 1.1.0, hyperfine 2.0.0, dust 1.2.6,
  and ouch 0.8.3 with declared SHA-256 pins and PATH entries. Ouch supplies
  archive operations using its own CLI, replacing the proposed 7-Zip addition.
- Generic `required_paths` for companion payload directories, checked during
  staging, already-current detection, deployment verification, and doctor.
  ExifTool preserves its adjacent `exiftool_files` payload. Its pin is manual:
  no automatic version discovery; recompute SHA-256 by hand for each bump.
- Existing installations can adopt the new declarations with
  `_sys\core\dispatch.bat migrate-layout`, followed by `engram update` to install the tools.

### Changed

- Shipped defaults refreshed to the latest validated releases: Git 2.56.0.windows.3,
  VS Code 1.143.1, PowerShell 7.6.8, Node.js 24.22.1 LTS, Python 3.15.1.

### Fixed

- Canaries now require exit code zero as well as matching output. Pinned tool
  updates require a fresh discovered checksum and discard obsolete algorithms.
- Deliberately manual tool pins remain visible as unchecked advisories without
  causing `engram update --check` to report a provider failure.

## [3.10.0] - 2026-10-21

### Added

- `refresh-runtimes` workflow (weekly and manual): discovers the latest validated
  Python, Node.js LTS, Git, VS Code and PowerShell, computes SHA-256 for every
  artifact, bootstraps and tests the result, then maintains one pull request.
- Dependabot pip updates for dev and runtime pins (grouped, weekly) in addition
  to GitHub Actions. Runtime pins live in `_sys/defaults/requirements-runtime.txt`
  and apply to fresh provisioning only.
- CI bootstraps the managed Python after the unit suite and requires the real venv
  refresh/regeneration test to run (`ENGRAM_REQUIRE_REAL_VENV=1`).

### Changed

- Shipped defaults refreshed: Python 3.15.0, Node.js 24.22.0 LTS; SHA-256 now
  pinned for all five base runtimes.
- `bootstrap.bat` no longer carries a hardcoded Python fallback and fails closed
  on missing or invalid runtime declarations.
- `engram isolation check` reports a missing optional extension as UNAVAILABLE
  instead of failing.
- Documentation reconciled with current status (CP949 gate policy, audit record,
  maintainer handoff, blueprint).

### Fixed

- Remove the inert `GEMINI_DIR` override and automatic `.engram/agy`
  directory creation. Document Antigravity CLI state in the user profile
  (`~/.gemini/antigravity-cli`) and non-portable login tokens in the OS keyring.

## [3.9.7] - 2026-10-17

### Changed

- `engram update` now notes when the Engram core result came from the discovery
  cache (up to 4 h old) and points to `engram update --refresh`, so a release
  published minutes ago is not mistaken for missing.

### Fixed

- Unit tests can no longer reach the real network: an autouse guard in
  `conftest.py` rejects non-loopback connections (opt out with
  `@pytest.mark.network`). `test_root_write_locations` now pins discovery
  instead of calling live release APIs.

## [3.9.6] - 2026-10-17

### Fixed

- Antivirus false positives on download: `Engram.exe` launcher now embeds
  product/version metadata and an asInvoker manifest (it was a bare unsigned
  6 KB stub that spawns `cmd.exe`, a common heuristic trigger).
- `test_updater` no longer queries the live Node.js index (patched the
  top-level `version_resolver` module), removing a CI flake on new releases.

### Changed

- Bundled defaults refreshed to latest: VS Code 1.142.0, PowerShell 7.6.7,
  SQLite 3.54.1, Git 2.56.0, Claude Code 2.1.302, Codex 0.163.0.

## [3.9.5] - 2026-10-12

### Fixed

- Layout migration defaults-base idempotence (F-05): adopt baseline when
  defaults are adopted so subsequent runs are pure no-ops with no backup,
  rewrite, or summary; suppress rewriting and backing up live declarations
  when unchanged, while changed declarations, stale baselines, and
  downgrades still execute migration.
- Guidance for unrecognized pip leftovers: clarify in doctor and repair that
  Engram will not move unrecognized package directories automatically,
  printing the exact manual recovery steps (stop python/peerhub processes,
  move to <sys>/data/backups/venv/manual/<timestamp>/ instead of deleting,
  and run pip check).

## [3.9.4] - 2026-10-12

### Fixed

- Route clean operation failure exit code 1 through PipelineFailure in
  dispatcher, ensuring Node.js latest/offline failures exit with one message
  and no traceback; preserve ordinary failures for non-usage codes 2-9.
- Preserve `--check` intent when delegating environment updates to the repair
  engine; ensure managed Python preview exits with code 1 for unchecked
  requested components, and offline checks never apply.
- Clarify that `--force` overrides minor Python planning readiness checks;
  staged restore failures and dependency-integrity verification still block
  execution.
- Condition Python up-to-date reporting on newer minor availability to prevent
  displaying "up to date" alongside newer-minor warnings.

### Deferred

- Layout migration defaults-base idempotence (F-05) deferred.

## [3.9.3] - 2026-10-12

### Fixed

- Preflight complete minor restores, including editable build/runtime dependencies;
  restore editables with dependency resolution and build isolation.
- Block rebuilt venv commits on failed pip check and roll back Python and venv.
- Exclude pip ~ metadata from snapshots and conservatively quarantine proven
  duplicates before patch and minor swaps, with journaled resume and undo.
- Report committed pin/manifest write failures with exit 1 and exact resume
  recovery guidance; retain pending writes and backups.

### Changed

- Preserve patch packages and offline capability; ambiguous pip remnants stay
  with warnings.

## [3.9.2] - 2026-10-12

### Fixed

- Advertise Python minor updates only after archive and baseline dependency
  readiness is verified; reuse readiness for execution preflight.
- Report blocked and unverifiable targets without executable update advice.
- Print one dispatcher failure and preserve preflight refusal exit 11.
- Suppress empty layout maintenance output and state writes.
- Remove unsupported package update advice, fix change-count prompts, and fail
  update checks when requested components remain unchecked.

### Changed

- Share baseline package declarations and use managed pip for target resolution.
- Use the selected changelog section for GitHub and WinGet release notes.
- Retain CI contract reports on success and failure; document the strict
  single-pass CP949 gate.

## [3.9.1]

### Added

- Make bare `engram update` a single point of contact for core, tools and
  managed Python advice (#38).

### Changed

- Publish version 3.9.1 and its WinGet manifests (#39, #40).

## [3.9.0]

### Added

- Make managed Python updates discover newer patches and guard minor jumps (#34).
- Add `--latest` and the `-y` / `-o` update shortcuts (#35).
- Add isolation provider contracts, Windows Sandbox, WSL2 and actionable
  isolation checks (#30-#33).

### Changed

- Publish version 3.9.0 and its WinGet manifests (#36, #37).

## [3.8.2]

- Detect and conservatively quarantine pip `~` leftovers (#25-#27).

## [3.8.1]

- Require attestation only from the first attested release (#23, #24).

## [3.8.0]

- Add provenance and upgrade gates; prune legacy migration (#11, #17-#21).

## Before 3.8.0

Releases 1.0.0 to 3.7.0 predate this file; their notes are the GitHub release
notes and tags. Known gaps there: 3.2.7 has no checked-in release
manifest, and 3.6.0 was published without assets (superseded by 3.6.1).
