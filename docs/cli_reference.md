# Engram command-line reference

This is the complete reference for the `engram` command (`engram.cmd` / `Engram.exe`). The same text is printed by
`engram <command> --help` and `engram help <command>`; those files (`_sys/core/help/<command>.txt`) are the single
source, and a unit test keeps the per-command blocks below identical to them. Run `engram help` for the short overview.

The command help below defines the supported verbs and flags.

## Command groups

Every command belongs to exactly one group.

| Group | Command | What it does |
|---|---|---|
| Daily use | [`engram open`](#engram-open) | Open a workspace in Engram |
| Daily use | [`engram update`](#engram-update) | Check for and apply updates |
| Daily use | [`engram python`](#engram-python) | Manage and select local Python runtimes |
| Daily use | [`engram apps`](#engram-apps) | Select and plan portable apps |
| Daily use | [`engram pack`](#engram-pack) | List, install, patch or remove managed app packs |
| Daily use | [`engram doctor`](#engram-doctor) | Report environment health (read-only) |
| Daily use | [`engram media`](#engram-media) | Review local media evidence and file exceptions |
| Daily use | [`engram menu`](#engram-menu) | Manage the Explorer right-click "Open in Engram" entry |
| Daily use | [`engram version`](#engram-version) | Print the Engram version |
| Health & repair | [`engram isolation`](#engram-isolation) | Check optional Sandbox and WSL2 providers (read-only) |
| Health & repair | [`engram repair`](#engram-repair) | Detect and fix environment drift |
| Health & repair | [`engram relocate`](#engram-relocate) | Re-anchor Engram after the folder moved |
| Health & repair | [`engram tidy`](#engram-tidy) | Clean temp files, caches and old environment backups |
| Backups & state | [`engram backup`](#engram-backup) | Back up personal AI data to a zip archive |
| Backups & state | [`engram restore`](#engram-restore) | Restore personal AI data from a backup archive |
| Backups & state | [`engram snapshots`](#engram-snapshots) | List, pin and restore environment backups |
| Removal | [`engram reset`](#engram-reset) | Delete personal AI data (start over, keep the programs) |
| Removal | [`engram uninstall`](#engram-uninstall) | Safe, allowlist-based uninstaller for Engram |

Calling `engram` with no command is the same as `engram open`. Paths require
explicit `engram open PATH`; relative paths use the caller directory.
`engram <command> --help`, `-h` and `/?` all show a command's help.

## Which command do I need?

| I want to... | Run |
|---|---|
| Start working in a folder | `engram open PATH` (or just `engram`) |
| Check available updates, including app packs and extra Python series | `engram update --check` |
| Apply updates after review | `engram update` (add `--yes` to skip the prompt) |
| Check updates outside the app pack scope | `engram update --check --without-pack` |
| Check updates outside the extra Python series scope | `engram update --check --without-python-versions` |
| Update a portable CLI in the development build | `engram update --manual --check` then `engram update --manual`. The catalog edit below applies to older clients without this flag. |
| Restore the previous portable CLI online | `engram rollback --only codex` |
| Select or inspect a local Python runtime | `engram python --help` |
| View local media reports | `engram media --help` |
| List, install or remove app packs | `engram pack --help` |
| Run media processing when ContentFlow is installed | `contentflow media --help` in an Engram terminal |
| Check a provider when the Local AI app is installed | `engram-ai --help` in an Engram terminal |
| Update only some tools | `engram update --only nodejs,vscode --yes` |
| Update a peer CLI (claude, codex, agy; never updated by `engram update`) | Edit its pin in `_sys\tool-catalog.v1.json` (`version` and `source.url`; for agy also `digest.value`), then `python _sys\core\provisioner.py ensure-peer-cli NAME` |
| Update only the embedded Python | `engram update --only python --yes` |
| Find out what is wrong | `engram doctor` |
| Fix a broken Python/venv, launchers or manifest | `engram repair`, then `engram repair --apply` |
| Fix things after moving or renaming the folder | `engram relocate`, then `engram relocate --apply` |
| Finish or undo an interrupted operation | `engram repair --resume` or `engram repair --rollback` |
| Inspect a journal with no readable phase | `engram repair --archive-journal`. [Damaged journal procedure](env_resilience_guide.md#damaged-environment-journal) |
| Check whether Windows Sandbox / WSL2 isolation is available | `engram isolation check` |
| Reclaim disk space | `engram tidy`, then `engram tidy --apply` |
| Get rid of leftover `_sys\env\<name>_old` folders | `engram tidy --adopt-legacy --apply` (kept 14 days) or `engram tidy --purge-legacy --apply` (now) |
| See, protect or restore environment backups | `engram snapshots list`, `pin NAME`, `restore NAME` |
| Save my AI settings, memory and sessions | `engram backup` |
| Put them back (new PC, mistake) | `engram restore PATH`, then `engram restore PATH --apply` |
| Start over but keep the programs | `engram reset`, then `engram reset --apply` |
| Add or remove the right-click entry | `engram menu enable` / `engram menu disable` |
| Remove Engram | `engram uninstall --dry-run`, then `engram uninstall` |

## Safety model

- **Preview first.** New plans for `tidy`, `repair`, `relocate`, `restore`, `reset` and `snapshots restore` preview
  until `--apply`. Recovery (`--resume`/`--rollback`) executes directly and rejects `--dry-run` with exit 2.
  Update core/tools and uninstall execute after a prompt, skipped by `--yes`; managed environment updates and
  `update --latest` preview until `--yes`. Update offers `--dry-run`/`--check`; uninstall offers `--dry-run`.
  `backup`, `open`, `doctor`, `isolation check`, `menu status` and `snapshots list` do not delete anything.
- **Move, never delete.** Replaced Python trees, venvs, package lists and state files are moved into the backup
  registry (`_sys/data/backups/env/<kind>/<name>`, each with a `BACKUP.json` marker) before anything is changed.
  Only `engram tidy` removes registry entries, only expired ones, never pinned or still-pending ones, and
  `tidy --purge-legacy` only ever touches `legacy-old` entries.
- **Journal and lock.** Environment changes (`repair`, `relocate`, `update --only python|venv|packages`) run under
  the environment lock and write a crash-safe journal (`_sys/data/state/env-op.journal.jsonl`). If one is
  interrupted, every command except `help`, `version`, `doctor`, `isolation`, `repair`, `relocate` and `snapshots`
  refuses with exit 14 until you run `engram repair --resume` or `--rollback`.
  `engram update` can recover interrupted pack transactions. Core and tool update apply also holds the environment lock in the updater process.
  `snapshots` stays usable for list/show/pin/unpin and the restore preview (`--dry-run` wins over `--apply`), but
  `snapshots restore --apply` also refuses with exit 14 (#112). Order: name/kind errors (exit 11) first, then the open
  journal (exit 14, checked again under the lock), then the environment lock (busy: exit 11); it never overwrites an existing target. `tidy` skips backups while the lock is held or a journal is open.
- **Personal data reset is limited to snapshot coverage.** `reset` deletes only archived portable files;
  credentials, secrets, uncovered `.engram/` files and workspace projects remain.
  `uninstall --purge-data` requires the folder name typed, even with `--yes`.
- **Default adoption and layout maintenance.** `_sys\core\dispatch.bat migrate-layout` explicitly adopts new
  shipped defaults. Confirmed `engram update` runs layout maintenance automatically without adding new default
  components (`merge_defaults=False`). Public read-only and preview verbs never trigger this maintenance.

### Shared flags

| Flag | Meaning everywhere it exists | Where it differs |
|---|---|---|
| `--apply` | Execute a new plan. | `repair`, `relocate` and `reset` still ask unless `--yes`. Ordinary `tidy`, `restore` and `snapshots restore` do not ask; `tidy --purge-legacy` does. Update uses `--yes` for managed environment plans; uninstall accepts `--apply` as a no-op. |
| `--dry-run` | Preview only; always wins over `--apply`. | With repair/relocate `--resume` or `--rollback`, usage error (exit 2). Update also offers `--check`; uninstall offers only `--dry-run`. Not offered by `doctor`, `isolation`, `menu`, `backup` or `open`. |
| `--yes`, `-y` | Skip ordinary confirmation prompts. | Also authorizes managed environment updates and `update --latest`. For tidy, only the legacy-purge prompt. `uninstall --purge-data` still requires the typed folder name. |
| `--json` | Machine-readable output. | `doctor`, `isolation check`, `repair`, `relocate` and `snapshots list`. |
| `--only LIST` | Limit to the named parts (comma-separated). | `update`: tools/components; `repair`/`relocate`: python,venv,registry,state,ai-state,manifest,packages; `tidy`: cleanup categories. |
| `-h`, `--help`, `/?` | Show help; never changes anything. | none |

### Errors

An unknown command or option prints one `[Error] ...` line, a `Did you mean '...'?` line when something similar
exists, and a pointer to the right help (`Run 'engram <command> --help' for usage.`), then exits with code `2`.
`help` and `version` reject surplus operands the same way. There is never a traceback for a usage mistake.
`--help` always works, even when Engram is not set up.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success, nothing to do, or a preview was shown |
| 1 | failure, including "Engram is not set up" when initialization is required; also AI CLI running refusals and `doctor` findings |
| 2 | usage error (unknown command, option or argument) |
| 3 | declined at a prompt (`update`, `reset`, `uninstall`, `tidy --purge-legacy`); repair, relocate and managed environment updates use 10 |
| 10 | declined at the prompt (`repair`, `relocate`, `update --only python|venv|packages`) |
| 11 | precondition failed, nothing was changed (also: no terminal and no `--yes`; `tidy --purge-legacy` refused by the lock or the running interpreter) |
| 12 | verification failed and the change was rolled back |
| 13 | rollback failed |
| 14 | an unfinished operation (journal) blocks the request, or the environment lock blocks core and tool update apply |

The initialization-failure meaning is common to commands that require setup. Each command adds its specific
exit-code meanings below.

## Retired commands

`install`, `setup`, `status`, `register`, `unregister`, `menu-cleanup`, `cleanup`, `launch` and `start` exist only to
point at their replacement: each prints it and exits `2`.

## Command reference

### Daily use

#### engram open

```text
engram open - open a workspace in Engram

Usage: engram open [PATH] [ARGS...]
       engram                   open the default workspace

Description:
  Opens PATH as a workspace: a folder starts VS Code there; a file is run
  (.py with the managed Python, .bat/.cmd/.exe directly, anything else with its
  default app). Without PATH the default workspace is opened.
  Set ENGRAM_STARTUP to cmd for a shell only or to an absolute .exe path
  for a single application. Clear it to restore the VS Code default.
  Explicit paths take precedence over ENGRAM_STARTUP.
  Relative PATH uses the caller directory. Scripts and executables take ARGS.
  Use explicit open PATH; bare paths are not commands.
  Double-clicking Engram.exe opens VS Code without a persistent console.
  The first run keeps the console for setup.
  Running engram with no arguments in a terminal keeps the sandbox shell.
  VS Code output no longer prints in the terminal; it goes to the launcher
  log: _sys\data\logs\launcher\vscode.log
  Hidden-mode launcher diagnostics and failures go to start_*.log in the
  same folder. If nothing opens and no new log appears, run engram in a
  terminal to see the error.
  On the very first run (no managed Python yet) it offers to set Engram up
  in this folder and to add the right-click "Open in Engram" menu entry.
  A folder literally named like a command (for example "update") is only
  opened through the explicit form: engram open update

Options:
  PATH             Folder or file to open (default: the default workspace)
  -h, --help, /?   Show this help (default: off)

Examples:
  engram
  engram open .
  engram open C:\work\project
  engram open tools\build.cmd

Exit codes:
  0   opened or help shown. Scripts and executables return their exit code.
  1   setup declined/failed, or the requested editor could not launch
  2   path not found or unknown option
  14  an interrupted environment operation blocks Engram (run: engram repair)

See also:
  engram menu      right-click integration
  engram doctor    check the environment
```

#### engram update

```text
engram update - check for and apply updates

Usage: engram update [--yes] [--check | --dry-run] [--refresh]
                     [--only NAMES] [--offline]
                     [--without-pack] [--without-python-versions]
       engram update --only python|venv|packages [options]
       engram update --only python-versions [--check | --dry-run | --yes]
                     [--offline] [--json]
       engram update -o python|nodejs --latest [-y] [options]

Description:
  --manual --check compares portable versions with vendor releases.
  --manual selects one installed tool. For a specific npm version use
  --only codex or --only claude with --to. Confirm the change or pass -y.
  Engram verifies the local version independently. PeerHub is optional.
  Run compatibility checks separately after updating if you use PeerHub.
  ExifTool and agy require a reviewed archive pin. Rollback reinstalls the
  previous pin online. Close the selected tool before applying changes.
  Bare update, --check and --dry-run show what is outdated and exact next
  commands. Core and tools apply here after confirmation (or with -y).
  Unscoped update includes managed app packs. It verifies the shipped
  signed catalog, installed programs and available local release archives.
  Confirmed same-minor patches download missing archives if the catalog
  supplies a URL. Pack checks and previews never download archives.
  Confirmed updates also restore changed programs, one journal per pack.
  An interrupted pack change is finished when its last step completed and
  rolled back otherwise. Unresolved packs appear
  under "Not checked".
  --without-pack excludes that scope from the unscoped update.
  Use --only packages for Python libraries in the managed venv.
  Anything that cannot be checked is listed under "Not checked" and is never
  counted as up to date. Unlike tidy/repair, update is plan + prompt rather
  than dry-run + --apply: --yes is what skips the prompt.
  python, venv and packages are managed environment components: they run
  through the journaled repair engine (a backup is taken before the swap,
  dry-run by default, --yes applies) and cannot be mixed with tool names.
  Core and tool apply uses the shared environment lock. Exit 14 means
  another operation holds it or environment recovery is pending.
  Online checks already fetch fresh metadata. Offline mode uses the local
  archive cache and the reviewed pins; --refresh requires online mode.
  --latest requires --only python or --only nodejs and defaults to a dry-run
  plan; add --yes to apply. It cannot be combined with --to.

  Python defaults to the latest patch in the installed minor. Offline or failed
  discovery falls back to the pin; default updates never downgrade or cross
  a minor. --latest selects the highest stable Python, including minor jumps,
  and never downgrades. Failed/offline discovery reports latest unavailable
  and fails without falling back to the pin. Major jumps still need
  --allow-major-runtime-upgrade. Every minor jump checks the embed zip and
  managed pip resolution of the complete baseline before any swap.
  Without a pinned SHA-256, a warning and the computed hash are printed;
  the hash is recorded in the journal and still gates cached archive reuse.
  Python shows installed, latest patch (same minor) and latest minor only
  when newer versions exist; otherwise it says up to date or could not check.
  Minor update advice requires verified archive and dependency readiness.
  Dependency blocks show recovery steps; apply requires a passing check.
  Unverifiable targets show warnings without apply advice.
  Next steps lists verified minor and applicable patch/core/tool commands.
  Package advice requires evidence that packages are outdated.
  Example --check output (versions are illustrative):
    Python:
      Installed: 3.13.7
      Latest patch (same minor): 3.13.9
      Latest minor: 3.14 (3.14.8)
      Patch update: engram update -o python -y
    Python 3.14 dependency readiness verified.
      Next: engram update -o python --latest -y
    Next steps:
      engram update     Apply core + tools after confirmation
      engram update -y  Apply core + tools without prompting
      engram update -o python -y
      engram update -o python --latest -y

Extra Python series:
  Unscoped update shows patches for registered extra Python series, if any.
  Each series takes the newest compatible patch in its installed minor and
  retains the previous build. The same confirmation covers extra Python and
  the other changes. --check and --dry-run only show the plan.
  Each confirmed series patch uses its own transaction before core and tool
  apply. A series failure exits 1 and preserves other successful changes.
  A pending environment journal blocks core and tool apply with exit 14.
  Offline patches use cached archives. Missing archives and failed online
  discovery appear under "Not checked".
  Use --without-python-versions to skip extra series in an unscoped update.
  Use --only python-versions to preview just the extra series, or add --yes
  to apply that scoped plan.

Venv:
  A PATCH swap keeps env/venv and its packages and refreshes the interpreter
  link. A MINOR swap rebuilds env/venv using virtualenv (embedded Python has
  no stdlib venv), reinstalls the baseline for the new interpreter, restores
  requested packages at their recorded versions, and reinstalls editable
  installs whose path still exists. Missing paths are skipped and reported.
  Minor restore preflight checks editable builds and dependencies before
  any managed change. Rebuilt venvs must pass pip check before commit.
  --force can waive planning readiness checks; actual staging, package
  restore failures and dependency-integrity checks still block the update.
  Both swaps quarantine metadata-proven pip ~ duplicates with a healthy
  canonical RECORD; ambiguous or unsafe entries stay with warnings.
  Snapshots ignore ~* distribution metadata. Patch packages and offline
  capability remain preserved.
  Failures before commit roll back both Python and venv trees.
  Failed pin/manifest writes after commit exit 1 and keep the update.
  Fix write access or available disk space, then run engram repair --resume.

Python dependency blocks:
  Minor updates preserve the installed baseline package versions. The warning
  includes the failing requirement or conflict when pip supplies one, and
  explicitly says when no specific dependency diagnostic is available.
  The new Python is not broken; the currently installed package versions
  could not be carried over. An older package may lack a wheel even when a
  newer package works. Update the baseline packages, then re-check the target:
    engram update -o packages -y
    engram update -o python --latest --refresh --check
  Only if that check passes, apply Python and check its health:
    engram update -o python --latest -y
    engram doctor
  If it still blocks, investigate the reported requirement or conflict.
  With -o python --latest --check --json, readiness includes sanitized blocker,
  kind, advice and next_commands; apply/doctor require a passing check.
  The kind is advisory; ambiguous or overlapping diagnostics are unknown.

Options:
  --manual         Select a portable manual tool (default: off)
  --sync           Record the local version for one --manual --only tool
                   without changing pins or downloads (default: off).
                   Use --check to compare first. No network is required.
  --rollback       Reinstall one previous manual pin (default: off)
  --yes, -y        Apply without asking (default: plan for Python or --latest;
                   otherwise ask first)
  --check          Print the plan only; exit 1 for failed or unchecked
                   requested components (default: off; for scripts and CI)
  --dry-run        Discover and show the plan, apply nothing (default: off)
  --refresh, -r    Ignore the discovery cache and re-check online (default:
                   use the cache)
                   Core cache hits show the UTC check time (or unknown),
                   including when no core update is available.
  --only, -o LIST  Update only these components, comma- or space-separated;
                   aliases cc, cx, ag work (default: unscoped update)
  --without-pack   Exclude managed app packs from an unscoped update
                   (default: off).
  --without-python-versions
                   Exclude extra Python series from an unscoped update
                   (default: off). Cannot be combined with --only.
  --exact COPY=VERSION  Select a protected change (repeatable, default none).
  --allow-major-runtime-upgrade
                   Let a base runtime cross a major version, e.g. Node.js
                   22 to 24 (default: off; major jumps are shown, not applied)
  --to X.Y.Z       With --only python: explicit target (default: latest
                   patch in the installed minor). With codex or claude:
                   select a manual npm pin (default: no manual update).
  --latest         With --only python or nodejs: discover the latest version;
                   Python uses the highest stable release, Node its existing
                   channel and major guard. No pin fallback (default: off)
  --all-packages   With -o packages only: upgrade baseline plus requested
                   non-editable extras (default: baseline only). Does not
                   affect Python swaps.
  --force          With --only python: reinstall even when already current;
                   override minor planning readiness checks (default: off).
                   Restore preflight and pip check remain mandatory.
  --json           With python, venv, packages or python-versions: print a
                   machine-readable result (default: off)
  --offline        Use local files and metadata for Python and extra Python
                   series. Skip pack downloads (default: off).
  -h, --help, /?   Show this help (default: off)

Examples:
  engram update
  engram update --manual --check
  engram update --manual --sync --only agy --check
  engram update --manual
  engram update --only codex --manual
  engram update --only codex --to 0.179.0
  engram rollback --only codex
  engram update --yes
  engram update --check
  engram update --check --without-pack
  engram update --check --without-python-versions
  engram update --only nodejs,vscode --yes
  engram update --only python --yes
  engram update --only python-versions --offline --check --json
  engram update --only python --to 3.14.8 --yes
  engram update -o python --latest -y
  engram update -o nodejs --latest
  engram update --only nodejs --allow-major-runtime-upgrade --yes

Exit codes:
  0   success or nothing to do; --check completed all requested checks
  1   an apply failed, --check found an unchecked item, or packs are unresolved
      (manual-only items such as claude, codex and agy still exit 0)
  2   usage error (unknown option or component)
  3   declined at the prompt
  10-14  managed environment codes; 11 is preflight refusal before mutation

See also:
  engram doctor    what is installed and healthy
  engram snapshots   the backups an update leaves behind
  engram tidy      remove old backups once you are happy

Confirmed updates maintain layout, merge declarations, retire obsolete shipped
files, and clean preserved update staging. Preview and --check skip this
maintenance.
```


Minor-update readiness probes the embed archive with HEAD and resolves the complete baseline for
`win_amd64` using managed pip for the target interpreter. A locally computed hash is not a publisher-provided
digest; unpinned Python archives are fetched over HTTPS from python.org.

Bootstrap installs only the validated `runtimes.json` pin. Its newer-version notice points to
`engram update --check`; `--skip-update` skips that notice check for compatibility.

#### engram python

```text
engram python - manage local Python runtimes

Usage: engram python ACTION --help
       engram python list [--json]
       engram python where [3.MINOR] [--json]
       engram python where --app NAME [--json]
       engram python doctor [3.MINOR] [--scan-processes] [--backup ZIP]
                            [--json]
       engram python run [3.MINOR] -- PYTHON_ARGS
       engram python use [3.MINOR]
       engram python install SERIES [SERIES ...] | --all-supported
       engram python update [SERIES ...] [--check | --yes]
       engram python pin SERIES [--json]
       engram python unpin [--json]
       engram python rebind --app NAME --lock REF --probe MODULE
                           [--apply] [--json]
       engram python rollback-app --app NAME --to-env ID --probe MODULE
                                 [--apply] [--json]

Description:
  List the legacy binding and registered active builds. Where prints the
  executable selected for the current project and requested series.
  Doctor reports missing builds and environments, recovery state and known
  references. The optional process scan reports exact observed runtime
  images. Explicit same-installation backups can also report a protected
  build. This is a partial observation. Other references remain unknown.
  Run launches that interpreter from the caller's directory and forwards
  everything after -- as Python arguments, including --help. Without a
  series, run uses the legacy venv unless the project has an exact Python
  pin. A different series request conflicts with that pin. Install adds
  stable Windows x64 builds. It
  previews the candidates, asks for confirmation and checks each runtime
  in an isolated test venv before publishing the registry.
  Update checks installed extra series for newer compatible patches. The
  prior build stays available to exact consumers and project pins.
  Use opens a child CMD shell with the selected runtime and Windows system
  paths. Type exit to return to the parent shell.
  Pin selects the current exact build. Unpin removes this installation's pin.
  Both use the nearest Git root or the current directory outside Git.
  Rebind previews an opted-in app's new environment on its active patch.
  Apply verifies its exact local wheel lock and import probe, then publishes
  the new binding and keeps the previous environment.
  Rollback-app verifies an earlier registered app environment and switches
  the app binding. Where with --app and --json lists retained generations.

Options:
  --json           Print one JSON object for inventory, install or pins
                   (default: off)
  --all-supported  Select all eligible series in the current catalog
                   (default: explicit series)
  --offline        Use reviewed pins and cached archives (default: off)
  --cache-dir DIR  Read archives from DIR (default: Engram's setup cache)
  --dry-run        Show the plan without installing (default: off)
  --scan-processes  Observe live runtime executable paths in doctor
                   (default: off)
  --backup ZIP     Observe references from a runtime ZIP in doctor;
                   repeat up to 16 times (default: none)
  --check          Preview extra-series update candidates (default: off)
  --yes, -y        Approve the shown selection automatically (default: off)
  --app NAME       Select a registered app
                   (default: none)
  --lock REF       Target patch wheel lock reference (default: none)
  --to-env ID      Earlier registered environment for rollback-app
                   (default: none)
  --probe MODULE   Import a trusted module in the candidate (default: none)
  --apply          Publish after app transition checks (default: preview)
  -h, --help, /?   Show this help (default: off)

Examples:
  engram python list --json
  engram python where
  engram python where 3.14
  engram python where --app demo --json
  engram python doctor --scan-processes --json
  engram python doctor --backup D:\backups\runtime.zip --json
  engram python run --help
  engram python run 3.14 -- --help
  engram python run 3.14 -- -m venv .venv
  engram python install 3.14 3.13 --dry-run
  engram python use 3.14
  engram python update 3.14 --check --json
  engram python pin 3.14
  engram python unpin

Exit codes:
  0   command completed
  1   health finding, unavailable interpreter or incomplete plan
  2   invalid arguments
  10  install declined or confirmation unavailable
  14  environment operation in progress or awaiting recovery
  A started child returns its own process exit code.

See also:
  engram doctor     check environment health
```

#### engram apps

```text
engram apps - select applications and review a portable change plan

Usage: engram apps [--update]
       engram apps init [--offline]
       engram apps enable-packs --offline
       engram apps recover resume | rollback
       engram apps list [--category NAME] [--json]
       engram apps inventory [--root DIR ...] [--json | --details]
                             [--write-report FILE]
       engram apps environment preview npm [--json]
       engram apps why ID
       engram apps review-portakit FILE [--json]
       engram apps verify-model ROLE --overlay STACK --from MODELS [--json]
       engram apps plan --add ID [--offline] [--write-plan FILE]
       engram apps plan --profile FILE [--offline] [--choose GROUP[=ID]]
       engram apps plan --update --add jq --from DIR
       engram apps plan --feature NAME [--choose GROUP=ID]
       engram apps plan --add ID [--update | --rollback | --remove]
       engram apps apply --plan FILE --approve DIGEST
       engram apps check [--offline] [--all] [--json]
       engram apps check --add ID [--from FILE [--lock FILE]] [--offline]
       engram apps import --from DIR|KIT.json [--dry-run | --save-profile FILE]
                          [--include-plugins] [--json]
       engram apps compare --from DIR|KIT.json [--json]
       engram apps import-settings ID --from DIR [--setting NAME]
                                   [--approve DIGEST]
       engram apps cache ID --from FILE
       engram apps path ID [--from DIR]
       engram apps run ID [-- ARG ...]
       engram apps check-system ID --from FILE [--json]
       engram apps system-result ID [--exit-code N | --from FILE]
       engram apps detach-system ID
       engram apps stage-system ID [--from FILE] [--offline]
       engram apps review-system ID

Description:
  The npm preview checks launcher and target file presence.
  Whether they work is untested.
  Inventory reads local component and environment metadata. Repeat --root
  to compare installations. --write-report requires a new file.
  On Windows, init prepares pinned Python for apps only after confirmation.
  On a fresh apps root, enable-packs reuses the verified cached archive.
  It creates a launcher and install ID only. Use another root for full setup.
  Use recover for interrupted app file operations. The menu marks required
  rows with +. Type back to clear a filter or exit. Use the numbered menu or
  preview a selection. Use ? for tasks, :NAME to toggle and ?N to compare.
  FILES previews independent file selections. APPLY confirms the reviewed
  plan in the menu. A plan command never installs anything. Only supported
  files and pinned Notepad++ plugins can be applied. Close the editor first.
  Import reads tool receipts or a PortaKit v1/v2 kit. Export IDs only.
  Review changed pins in a new plan. Pending tools stay excluded.
  Compare checks source files or saved kit choices against managed apps.
  CURRENT means the managed target matches the active catalog. Exit 3
  means review is needed. Close both copies before comparing.
  Plan with --from compares the reviewed PortaKit jq transition only.
  Check with --from verifies a core or peer download without installing it.
  Check shows installed tools, consumer targets and inspection errors.
  --all includes uninstalled catalogue tools. --offline skips availability
  lookups. --json includes the owner, exact ID, scope, state and reasons.
  Receipt state identifies versions recorded by the installation owner.
  Exit 0 means local inspection completed, including offline or absent tools.
  Exit 4 means some evidence could not be read or verified. A pending journal
  reports blocked changes. An unreadable journal also returns 4.
  An optional _sys/data/state/tool-consumers.json records project policies.
  A declaration can look like this.
    {"Example project":{"npm:@openai/codex@npm":
      {"pin":"2.4","tell_first":true,"hold":"release rehearsal"}}}
  Use the OWNER:ID@SCOPE key shown in the table or the full key from --json.
  For example, main:python@main selects the interpreter and
  pip-package:main:python@main selects the pip package. The shorthand
  ID@SCOPE or ALIAS@SCOPE works when unique, such as codex@npm. Unmatched or
  ambiguous declarations need review. A change to a protected copy requires
  --exact "OWNER:ID@SCOPE=VERSION" and the usual approval. First installs
  must match the pin. An automatic start keeps a copy when blocked.
  An invalid file or competing catalogue claims block changes. Tell-first
  prints a notice. Check names routes that are "not enforced yet", including
  apps enable-packs and portable bootstrap for the shared Python.
  See "What a pin does not cover yet" in docs/cli_reference.md.
  Check with --add or --feature still previews the selected apps or features.
  For a saved profile, --choose GROUP prompts for a replacement in a TTY.
  Cache verifies original files for offline plans. Run starts a managed EXE
  in the caller directory. External receipts never authorize execution.
  Install 7zip for both programs. Use run 7zip for the file manager and
  run 7z -- t archive.zip for the full CLI. Path accepts both names.
  Review-portakit compares .portakit-state.json pins without adopting files.
  Verify-model checks primary or light in a local model folder against
  a stack TOML. Check hardware separately before starting a server.
  Stage-system only saves hash-checked bytes. Verify publisher manually.
  Remove detaches the active pointer and keeps files. Use path for the
  verified entry point. Read docs/design/app-manager before piloting.

Options:
  --add ID           App, pk.profile/category or @group (repeat, default none).
  --feature NAME     Feature requirements (repeat, default none).
  --choose GROUP[=ID]  Bind a provider (default prompt or pending).
  --category NAME    Filter list (default all).
  --offline, --off   Refuse online access (default online allowed).
  --all              Show absent tools in bare check (default off).
  --portable-only    Block system/conditional routes (default off).
  --overlay FILE     Local guide projection for preview (default none).
  --update           Preview a pin change (default install).
  --rollback         Preview prior generation (default off).
  --remove           Preview detach (default off).
  --profile FILE     Replan saved IDs and options (default none).
  --save-profile FILE  Save selection only to a new file (default none).
  --write-plan FILE  Export to a new file (default stdout only).
  --root DIR         Inventory an installation (repeat, default current root).
  --details          Show components, evidence and limits (default summary).
  --write-report FILE  Save inventory to a new file (default stdout only).
  --plan FILE        Input for apply (default none).
  --approve DIGEST   Exact plan approval for apply (default none).
  --exact COPY=VERSION  Select a protected change (repeatable, default none).
  -h, --help, /?     Show this help (default: off).
  --from PATH        Input file, legacy root or model folder (default none).
  --lock FILE        Reviewed npm lock for local peer check (default none).
  --exit-code N      Record manual installer exit (default none).
  --dry-run          Review import without export (default review only).
  --include-plugins  Include eligible PortaKit plugin IDs (default off).
  --setting NAME     Import one setting (repeat, default all supported files).
  --json             Machine-readable output (default text).

Examples:
  engram apps list --category documents
  engram apps plan --feature ocr-ko --portable-only
  engram apps plan --add pandoc --write-plan preview.json
  engram apps check-system tesseract --from "C:\OCR\tesseract.exe"
  engram apps stage-system espeak-ng --offline --from espeak-ng.msi

Exit codes:
  Run returns the program exit code after launch.
  0  Complete or preview ready.
  1  Initialization declined or failed.
  2  Invalid usage or cancelled input.
  3  Choice, manual action or selected check needs review.
  4  Incomplete version view, blocked action, invalid data or failure.
  5  Stale approval.
  6  Offline cache miss in preview.
  9  Manual result pending, cancelled or unconfirmed.

See also:
  engram pack, engram python, engram repair
```

An example `_sys/data/state/tool-consumers.json` pins jq for one project.

```json
{"Example project": {"provisioner:jq@shared": {"pin": "1.8.1", "tell_first": true}}}
```

##### What a pin does not cover yet

- Setting up or updating the main Python environment and its packages, and applying or retiring separate pip environments.
- Installing or updating extra Python versions, changing the Python manager's runtime pin, restoring Python runtimes or environments, changing or rolling back the Python version used by an app, and repairing virtual environments.
- Installing, updating, removing, moving or recovering packs.
- Repairing or resuming an interrupted change, recovering an app, editor add-on or pip environment, and restoring a backup.
- Installing embedded Python and its starting packages during portable or apps-only setup, replacing the built-in Python with `engram update --only python`, and enabling packs with `engram apps enable-packs`.
- Merging local and shipped declarations during a layout migration, restoring declarations after a failed or deferred update, and installing a core update.
- Running npm maintenance directly and fully uninstalling Engram.
- A program's own updater can replace it at any start. VS Code can do this when its updater is enabled.
- A path containing a `%NAME%` reference can expand in a cmd retry command. Use the PowerShell retry for that path.

#### engram pack

```text
engram pack - list, install, patch or remove managed app packs

Usage: engram pack list [--json]
       engram pack install NAME [--from PATH] [--offline] [--yes] [--dry-run]
       engram pack install NAME --verify-only --from PATH
       engram pack patch NAME [--from PATH] [--yes] [--dry-run]
       engram pack remove NAME [--yes] [--dry-run]

Description:
  List releases in the signed catalog shipped with Engram and their local
  installation state. Install the approved Lite release for contentflow
  or ai. Engram reuses a verified local ZIP or downloads the signed catalog's
  archive after confirmation. Install needs a compatible managed Python.
  Python auto-provisioning commits separately, so the runtime remains
  available for reuse if the pack install rolls back.
  Use patch for one installed Lite pack with a local ZIP or verified
  cache. Close the app first. This command never downloads or updates
  core or other packs. Use engram update for online patches.
  For MIGRATION_REQUIRED,
  download the ZIP using the displayed URL, size and SHA-256. Verify it
  with --verify-only --from PATH while the current pack is installed.
  After verification succeeds, close the app, run engram pack remove NAME,
  then run engram pack install NAME --from PATH with the same ZIP.
  From the Engram folder, run bin\contentflow.cmd or bin\engram-ai.cmd.
  Remove deactivates the pack, removes its shim and moves program
  generations and venvs into the slot's app/quarantine directory.
  Pack data stays in place and a later install reuses it. Close all pack
  processes first. The launch gate cannot detect a process already running.

Options:
  NAME            Pack name (contentflow or ai)
  --from PATH     Approved local ZIP for install or patch (default: none)
  --offline       Use only verified cache or --from PATH (default: off)
  --verify-only   Verify the supplied ZIP against the signed catalog and
                  check the Lite archive structure without installing.
                  Requires --from PATH (default: off).
  --json          Machine-readable list output (default: off)
  --yes           Skip confirmation (default: off)
  --dry-run       Preview without writing or downloading (default: off).
                  Install shows the selected managed Python or verified
                  cached Python archive. It checks the local pack ZIP or
                  shows the download URL and size.
  -h, --help, /?  Show this help (default: off)

Examples:
  engram pack list --json
  engram pack install contentflow
  engram pack install ai --from ai-1.0.0.zip --yes
  engram pack patch contentflow --from contentflow-0.2.1.zip --dry-run
  engram pack install contentflow --verify-only --from contentflow-0.2.1.zip
  engram pack remove contentflow --dry-run

Exit codes:
  0   list, preview, verification, install, patch or removal succeeded, or no
      change needed
  1   catalog, archive or operation precondition failed
  2   unknown action, option or argument
  10  declined or non-interactive without --yes
  11  lifecycle lock is busy
  12  operation failed and was rolled back
  13  rollback failed
  14  an interrupted operation blocks the command

See also:
  engram python    provision a managed Python series
  engram update    check for pack updates or recover interrupted changes
  engram repair    recover interrupted pack changes
```

ContentFlow requires managed CPython 3.12. The AI pack uses a managed
CPython 3.12, 3.13 or 3.14 already present. If a compatible series is
missing, install uses the pinned 3.12 archive in
`_sys/data/setup-files/python-archives/`. You can also provision it in
advance with `engram python install 3.12`.

From another folder, use the full shim path, for example
`<Engram root>\bin\contentflow.cmd`.

If first install is interrupted, `engram update --yes` or either
`engram repair --resume` or `engram repair --rollback` rolls it back.
The verified ZIP cache and provisioned shared Python can be reused
when you retry the install.

#### engram doctor

```text
engram doctor - report environment health (read-only)

Usage: engram doctor [--json]

Description:
  Checks Python, the venv, managed tools, root-path hygiene (characters such
  as & % ^ ! in the folder path), context-menu registration, the environment
  manifest, a moved root, stale registry entries, the environment lock and any
  interrupted operation journal. Also checks declarative limitation warnings
  (special characters, code page, cloud-sync folders, and path length). It
  never changes anything and uses no network. It also works while an
  interrupted operation blocks other commands.
  Reports direct ~* pip leftovers in the managed venv's Lib/site-packages.
  Each path is marked removable or kept; these warnings never fail doctor.
  Preview safe quarantine with engram repair --only venv. Kept entries need
  pip install --force-reinstall <name>, or unrecognized, inspect manually.

Options:
  --json           Print machine-readable JSON instead of the report
                   (default: off, human-readable)
  -h, --help, /?   Show this help (default: off)

Examples:
  engram doctor
  engram doctor --json
  engram doctor --json > doctor.json

Exit codes:
  0   healthy
  1   needs attention (the report names the fix: repair, relocate, ...)
  2   unknown option

See also:
  engram repair     fix what doctor reports
  engram relocate   fix a moved folder
  engram tidy       reclaim disk space
```

#### engram menu

```text
engram menu - Engram Right-Click Context Menu Management

Usage: engram menu [status|enable|disable|clean]

Description:
  Actions accept no extra operands.
  Manages the Explorer right-click entry "Open in Engram". It writes only
  per-user registry keys (no administrator rights). With no subcommand it
  shows the status. All subcommands are safe to repeat.

Options:
  status           Show whether the entry is registered (default subcommand)
  enable           Add "Open in Engram" to the Explorer context menu
  disable          Remove the entry again
  clean            Drop stale entries left by an old or moved installation
  -h, --help, /?   Show this help (default: off)

Examples:
  engram menu
  engram menu enable
  engram menu clean       after moving or renaming the portable folder

Exit codes:
  0   ok
  1   the registry change failed
  2   unknown subcommand
  14  an interrupted environment operation blocks Engram (run: engram repair)

See also:
  engram relocate   re-anchor the install after a move
  engram doctor     reports stale or missing menu entries
```

#### engram version

```text
engram version - print the Engram version

Usage: engram version
       engram --version | -v

Description:
  Prints the installed Engram version and runtime name. Works even when the
  environment is not set up or an operation was interrupted.

Options:
  -h, --help, /?   Show this help (default: off)

Examples:
  engram version
  engram --version
  engram -v

Exit codes:
  0   version or help shown
  2   surplus operands

See also:
  engram doctor    full environment health report
  engram update    check for a newer version
```

### Health & repair

#### engram media

```text
engram media - Review local media capabilities and file exceptions
Usage: engram media INVENTORY (--output FILE | --watch-reports DIR) [options]

Description:
  Render an offline HTML snapshot or open a foreground loopback view of
  published local converter reports, with file outcomes and exceptions.
  Use contentflow media --help for OCR, transcription and speech synthesis
  when the ContentFlow app is installed. This report reads local evidence.

Options:
  --output FILE             New offline HTML file (default: none).
  --watch-reports DIR       View reports on 127.0.0.1 (default: off).
  --findings FILE           Local normalized exceptions (default: none).
  --markitdown-report FILE  Local-only results.json (default: none).
  --enable CAPABILITY       Include an optional model (default: none).
  --prefer-accelerator      Evaluate accelerators first (default: off).
  --canary ID=SHA256        Select exact workload evidence (default: none).
  --help, -h, /?            Show this help (default: off).

Examples:
  engram media host.json --output local-media.html
  engram media host.json --markitdown-report results.json --output review.html
  engram media host.json --watch-reports markdown\Reports

Exit codes:
  0  Snapshot created, live view stopped, or help printed.
  1  Engram is not set up or a runtime failure occurred.
  2  Invalid arguments, input evidence, or output path.

See also:
  docs/development/optional-pack/LOCAL_MEDIA_PORTAL.md
```

#### engram isolation

```text
engram isolation - Check optional isolation providers
Usage: engram isolation check [--json]

Description:
  Read-only probes for Windows Sandbox and WSL2. Missing or disabled optional
  providers are normal. Reports stable codes and setup guidance; changes no
  features, distributions, or files. WSL2 retains Windows interop and network
  access and is not security-equivalent to Windows Sandbox.

Options:
  --json          Emit provider codes and guidance as JSON (default: off).
  --help, -h, /?  Show this help (default: off).

Examples:
  engram isolation check
  engram isolation check --json
  engram isolation --help

Exit codes:
  0  Check completed, including UNAVAILABLE providers; or help printed.
  1  Internal error (for example, unreadable guidance configuration).
  2  Usage error (unknown action, option, or surplus argument).

See also:
  engram doctor --help
  docs/isolation_guide.md
```

See the [optional isolation guide](isolation_guide.md) for setup and troubleshooting.

#### engram repair

```text
engram repair - detect and fix environment drift

Usage: engram repair [--apply] [--dry-run] [--yes] [--only LIST] [--offline]
                     [--remap-ai-state] [--json]
       engram repair --resume | --rollback
       engram repair --inspect-journal
       engram repair --archive-journal [--yes]

Description:
  Finds a broken venv, stale launchers, a missing Python, a missing manifest
  or stale registry entries and plans the fix. New plans preview by default:
  nothing changes until --apply. Recovery executes directly. Every change
  runs under the environment lock and a crash-safe journal. Replaced
  Python/venv copies move into the backup registry (see 'engram snapshots'),
  never deleted. If a run is interrupted, other commands refuse to run
  (exit 14) until you finish it with --resume or undo it with --rollback.
  If managed Python is missing, only repair can recover using an alternate
  interpreter; use engram repair --resume or engram repair --rollback.
  Failed writes after commit exit 1 and keep the updated environment.
  Fix write access or available disk space, then run engram repair --resume.
  Pending writes block new operations; committed swaps cannot be rolled back.
  For an interrupted file exchange, use --rollback or --resume. Repair checks
  the installed files and revision before confirming an uncertain commit.
  Otherwise it makes non-commit durable before restoring the previous files.
  If repair reports an obstruction, clear it and repeat the printed command.
  The retained exchange files stay in place until recovery is durable.
  If the journal has no readable phase, --archive-journal shows its last
  readable records, consistency findings, and any unfinished recovery work.
  Follow the printed recovery steps before adding --yes. The original journal
  moves unchanged to a dated folder under _sys/data/state once recovery work
  is clear. Run the doctor command printed after the move.
  For a locked journal, close the program holding it and retry.
  --only venv also previews ~* pip leftovers in managed Lib/site-packages.
  --apply quarantines recognized pip duplicates only when sibling RECORD files
  verify a healthy install. Shared namespace directories alone are not proof.
  Bytecode, INSTALLER and RECORD-self entries are ignored; missing optional
  REQUESTED, direct_url.json and top_level.txt metadata is tolerated.
  Unknown, inconclusive or broken copies stay; inspect unrecognized dirs
  manually (Engram will not move them automatically; stop running processes,
  move to <sys>/data/backups/venv/manual/<timestamp>/, and run pip check).
  Destinations over 240 characters stay: path too long to quarantine safely.
  Kept entries need pip install --force-reinstall <name>, or manual inspection.
  Active pip/python holders block quarantine. Move failures roll back earlier
  moves and fail repair; rollback verifies backup operation and source
  identity.

Options:
  --apply          Execute the plan (default: off, preview only)
  --dry-run        Preview only; wins over --apply (default: on for new plans;
                   cannot combine with --resume or --rollback)
  --yes, -y        Do not ask for confirmation with --apply (default: ask;
                   without a terminal --yes is required)
  --only LIST      Limit to: python,venv,registry,state,ai-state,manifest,
                   packages (comma-separated; default: legacy checks).
                   Use python-versions alone to rebuild missing extra builds
                   from exact archives in Engram's local Python cache.
                   Use python-envs alone to rebuild missing managed venvs
                   from their exact lock and wheel cache.
  --offline        Never download anything (default: off)
  --remap-ai-state Also rewrite folder paths inside AI CLI state after a move
                   (default: off)
  --resume         Retry pending writes or continue an interrupted operation
                   (default: off;
                   mutually exclusive with --rollback)
  --rollback       Undo an interrupted operation (default: off)
  --inspect-journal  Show what the journal permits and print the next command
                     (default: off)
  --archive-journal  Preview moving a journal that has no readable phase
                     (default: off)
  --json           One final JSON plan/result in every mode (default: off)
  -h, --help, /?   Show this help (default: off)

Examples:
  engram repair
  engram repair --apply
  engram repair --apply --yes --only venv
  engram repair --only python-versions --offline --dry-run
  engram repair --json
  engram repair --resume
  engram repair --rollback

Exit codes:
  0   ok, or nothing to repair, or preview shown
  1   committed environment has pending state writes (use --resume)
  2   usage error, including invalid --only or conflicting recovery flags
  10  declined at the prompt
  11  precondition failed, or no terminal and no --yes (nothing was changed)
  12  verification failed and the change was rolled back
  13  rollback failed (run: engram repair --rollback)
  14  the journal blocks the request (follow the recovery step shown)

See also:
  engram relocate    the same engine, for a moved or renamed folder
  engram snapshots   the backups repair creates
  engram doctor      what is wrong, read-only
```

#### engram relocate

```text
engram relocate - re-anchor Engram after the folder moved

Usage: engram relocate [--from OLD_PATH] [--apply] [--dry-run] [--yes]
                       [--remap-ai-state] [--offline] [--only LIST] [--json]
       engram relocate --resume | --rollback

Description:
  After the portable folder was moved or renamed (or copied to a new PC),
  fixes everything that still points at the old location: the venv, its
  launchers, registry hints and, optionally, paths inside AI CLI state.
  It runs the same engine and plan as 'engram repair' (plus --from), so the
  safety is identical: preview by default, environment lock, crash-safe
  journal, backups moved into the registry and never deleted.
  After a move, active Lite pack venvs rebuild offline from their local
  generation wheels with managed Python (included in the venv scope).
  Recovery (--resume/--rollback) executes directly. If managed Python is
  missing, alternate-interpreter recovery is available only via repair:
  use engram repair --resume or engram repair --rollback.
  Failed writes after commit exit 1; fix write access or available disk
  space, then run engram repair --resume to retry pending writes.

Options:
  --from OLD_PATH  The previous location, if Engram cannot detect it
                   (default: auto-detected from the manifest)
  --apply          Execute the plan (default: off, preview only)
  --dry-run        Preview only; wins over --apply (default: on for new plans;
                   cannot combine with --resume or --rollback)
  --yes, -y        Do not ask for confirmation with --apply (default: ask;
                   without a terminal --yes is required)
  --remap-ai-state Also rewrite folder paths in AI CLI state (default: off)
  --only LIST      Limit to: python,venv,registry,state,ai-state,manifest,
                   packages (default: legacy checks).
                   Use python-envs alone to rebuild stale managed venvs
                   from their exact lock and wheel cache.
  --offline        Never download anything (default: off)
  --resume         Continue an interrupted operation (default: off;
                   mutually exclusive with --rollback)
  --rollback       Undo an interrupted operation (default: off)
  --json           One final JSON plan/result in every mode (default: off)
  -h, --help, /?   Show this help (default: off)

Examples:
  engram relocate
  engram relocate --apply
  engram relocate --from D:\old\Engram --apply --yes
  engram relocate --apply --remap-ai-state
  engram relocate --only python-envs --offline --dry-run

Exit codes:
  0   ok, nothing to do, or preview shown
  1   committed environment has pending state writes (use --resume)
  2   usage error, including invalid --only or conflicting recovery flags
  10  declined at the prompt
  11  precondition failed, or no terminal and no --yes (nothing was changed)
  12  verification failed and the change was rolled back
  13  rollback failed (run: engram relocate --rollback)
  14  an unfinished operation blocks the request (use --resume/--rollback)

See also:
  engram repair    broken venv or Python without a move
  engram menu clean   drop stale right-click entries after a move
  engram doctor    detects a moved folder
```

#### engram tidy

```text
engram tidy - clean temp files, caches and old environment backups

Usage: engram tidy [--apply] [--dry-run] [--deep] [--only LIST]
                   [--keep N] [--max-size-gb N]
                   [--adopt-legacy] [--purge-legacy [--yes]]

Description:
  Sweeps regenerable debris. It previews by default: it prints, per category,
  what would be deleted and how big it is, and deletes nothing until --apply.
  Categories (select with --only, default: all):
    tmp                   loose files in the root tmp/ folder (over 7 days old)
    data_temp             known test/probe debris in _sys/data/temp (older
                          than 5 days)
    brain                 old Antigravity task logs (older than 14 days)
    vscode                old VS Code session logs (the newest 2 are kept)
    pytest_cache          pytest temp rotation folders (older than 5 days)
    winget_cache          WinGet download cache
    npm_cache             npm download cache
    pip_cache             pip download cache
    vscode_cache          VS Code renderer/extension caches (skipped while
                          VS Code is running)
    pycache               __pycache__ folders under _sys (not env/ or tools/)
    pytest_cache_default  _sys/tests/.pytest_cache
    launcher_logs         launcher logs except the newest 5 (only with --deep)
    backups               expired entries of the environment backup registry
                          (see 'engram snapshots'): per-kind age limit, a
                          minimum kept per kind, and a size cap
    env_op_runners        leftover Python-swap runner copies (over 3 days old)
  Never touched: workspace/, .engram/, _archive/, the managed Python itself
  (only its pip cache), data/state, runtimes.json, the tool catalog, root
  *.md files, pinned backups, backups still pending or owned by a running
  operation, registry folders without a marker, and any <name>_old folder
  unless you ask (below). While an environment operation holds the lock or an
  interrupted-operation journal exists, backups are skipped entirely.

  The _old workflow: when Python/Node/VS Code/... is replaced, the previous
  copy may remain as _sys/env/<name>_old. To get rid of it:
    1. engram tidy --adopt-legacy            preview what would be adopted
    2. engram tidy --adopt-legacy --apply    move them into the registry as
                                             'legacy-old' (kept 14 days, then
                                             removed by a normal tidy)
    or in one step, with no 14-day wait:
    3. engram tidy --purge-legacy            preview: lists every item, size
    4. engram tidy --purge-legacy --apply    adopt and delete them all now
  --purge-legacy never deletes pinned entries or any other backup kind,
  refuses while an operation journal is open or the environment lock is
  held, holds the lock while deleting, and refuses if the running Python
  interpreter lives inside what it would delete. Pin what you want to keep:
  engram snapshots pin NAME.

Options:
  --apply          Actually delete (default: off, preview only)
  --dry-run        Preview only; wins over --apply (default: on)
  --deep           Also clean old launcher logs and adopt <name>_old folders,
                   as --adopt-legacy does (default: off)
  --only LIST      Comma-separated categories from the list above (default:
                   all; launcher_logs only does something with --deep)
  --keep N         backups: keep at least N newest committed per kind; can
                   only raise the built-in minimum (default: built-in)
  --max-size-gb N  backups: size cap in GiB (default: the smaller of 2 GiB
                   and 10 percent of free space)
  --adopt-legacy   backups: move valid _sys/env/<name>_old folders into the
                   registry as 'legacy-old' (default: off, they stay put)
  --purge-legacy   Adopt AND delete every 'legacy-old' backup at once, no
                   14-day wait (default: off). Needs the 'backups' category.
                   With --apply it asks first.
  --yes, -y        Skip the --purge-legacy confirmation prompt (default: ask;
                   a closed stdin counts as "no")
  -h, --help, /?   Show this help (default: off)

Examples:
  engram tidy
  engram tidy --apply
  engram tidy --apply --only pycache,pip_cache
  engram tidy --adopt-legacy --apply
  engram tidy --purge-legacy
  engram tidy --purge-legacy --apply --yes

Exit codes:
  0   done, or preview shown
  1   a legacy purge deletion failed
  2   usage error (unknown option or category)
  3   --purge-legacy declined at the prompt
  11  --purge-legacy refused: environment lock held, or the running Python
      lives inside a deletion target
  14  --purge-legacy refused: an unfinished operation journal exists
      (run: engram repair --resume or --rollback)

See also:
  engram snapshots   list and pin environment backups
  engram repair      finish or undo an interrupted operation
  engram doctor      shows lock and journal state
```

### Backups & state

#### engram backup

```text
engram backup - back up personal AI data to a zip archive

Usage: engram backup [--out PATH] [--include-uncovered]
       engram backup --only python-runtime --out PATH [--include-artifacts]

Description:
  Packs the durable part of .engram/ (memory, settings, rules, skills,
  session transcripts; never credentials) into one .zip, and records what
  it skipped. It only reads your data, so it needs no preview and no
  confirmation; a managed AI CLI that is running only produces a warning.
  Credentials and secret filenames are excluded recursively in every copy.
  Declared SQLite databases use a consistent SQLite backup, including WAL.
  Existing archives are replaced atomically after the new archive is ready.
  This is not the environment backup registry: for replaced Python/venv
  copies see 'engram snapshots'.
  The python-runtime scope saves the exact registry and referenced wheel
  locks to a new ZIP. It requires an explicit .zip path and saves metadata
  by default. Add --include-artifacts to bundle all referenced interpreter
  archives and wheels from the managed offline cache.

Options:
  --out PATH           Where to write the archive (default:
                       _sys/data/backups/engram_backup_<timestamp>.zip);
                       a trailing \ or / means "a folder, use the default name"
  --include-uncovered  Also package discovered extra dotfolders and project
                       configs such as .peerhub (default: off)
  --only SCOPE        Select the python-runtime metadata scope (default:
                       personal data). Use it with an explicit --out ZIP.
  --include-artifacts  Include verified local interpreter archives and
                       wheels with --only python-runtime (default: off)
  -h, --help, /?       Show this help (default: off)

Examples:
  engram backup
  engram backup --out D:\backups\engram.zip
  engram backup --out D:\backups\
  engram backup --include-uncovered
  engram backup --only python-runtime --out D:\backups\runtime.zip

Exit codes:
  0   archive written
  1   backup failed
  2   usage error (unknown option, missing --out value)
  14  an interrupted environment operation blocks Engram (run: engram repair)

See also:
  engram restore     put an archive back
  engram snapshots   environment backups (Python/venv), a different thing

Empty directories are not preserved.
Existing folder bundles replace each directory payload; stale files are
removed.
```

#### engram restore

```text
engram restore - restore personal AI data from a backup archive

Usage: engram restore PATH [--apply] [--dry-run] [--force]
       engram restore PATH --only python-runtime [--apply] [--dry-run]
       engram restore PATH --only python-runtime --adopt [--apply]

Description:
  Restores .engram/ (and any extra items the archive recorded) from a .zip
  made by 'engram backup', or from an old folder-shaped bundle. It previews
  by default and changes nothing until --apply. It refuses while a managed AI
  CLI is running, and takes an automatic safety snapshot of the current
  destinations it will overwrite, including extras, unless --force is given.
  Secret files stay excluded. Redirected source/destination paths are refused.
  The python-runtime scope validates the metadata ZIP and needs the original
  installation identity. It fills missing registry and lock files and
  refuses conflicting destinations. A full pack also fills its referenced
  offline cache files. Preview and apply are offline. Explicit --adopt
  uses the current installation identity and requires vacant program
  paths and no conflicting registry.

Options:
  PATH             Backup .zip or bundle folder to restore (required)
  --apply          Actually restore (default: off, preview only)
  --dry-run        Preview only; wins over --apply (default: on)
  --force, -f      Overwrite existing live session/project data and skip the
                   automatic pre-restore snapshot (default: off)
  --only SCOPE     Select the python-runtime metadata scope (default:
                   personal data). Conflicting runtime files stay protected.
  --adopt          Adopt Python metadata into a replacement installation
                   identity with --only python-runtime (default: off)
  -h, --help, /?   Show this help (default: off)

Examples:
  engram restore D:\backups\engram.zip
  engram restore D:\backups\engram.zip --apply
  engram restore D:\backups\engram.zip --apply --force
  engram restore D:\backups\runtime.zip --only python-runtime --apply

Exit codes:
  0   restored, or preview shown
  1   refused (an AI CLI is running) or the archive is invalid
  2   usage error (no PATH, unknown option, extra argument)
  14  an interrupted environment operation blocks Engram (run: engram repair)

See also:
  engram backup    create an archive
  engram reset     delete personal AI data

Empty directories are not preserved.
Preview and --dry-run create no files or directories.
```

#### engram snapshots

```text
engram snapshots - list, pin and restore environment backups

Usage: engram snapshots list [--json]
       engram snapshots show NAME
       engram snapshots pin NAME | unpin NAME
       engram snapshots restore NAME [--apply] [--dry-run]

Description:
  Engram never deletes a replaced Python, venv or state file outright: it
  moves it into a backup registry under _sys/data/backups/env first. This
  command shows what is there. NAME is the folder name from 'list', or
  KIND/NAME when two kinds share a name. Pinned entries are never removed by
  'engram tidy'. restore previews by default. restore --apply is refused
  (exit 14) while an operation journal is open; finish or undo it first
  (engram repair --resume | --rollback). The environment lock serialises
  it (busy: exit 11), and it never overwrites an existing target. Python
  and venv backups are not restorable yet. Keep them; repair fixes the
  current environment.

Options:
  list             One line per backup: kind, name, state, size, pin
  show NAME        Print one backup's marker (what, when, why, where from)
  pin NAME         Exempt a backup from tidy
  unpin NAME       Make it eligible for tidy again
  restore NAME     Move a backup's payload back to where it came from
  --json           With list: machine-readable output (default: off)
  --apply          With restore: do it (default: off, preview only)
  --dry-run        With restore: preview only; wins over --apply (default: on)
  -h, --help, /?   Show this help (default: off)

Examples:
  engram snapshots list
  engram snapshots list --json
  engram snapshots pin 20261002T010000Z-before-update
  engram snapshots restore state/20261002T010000Z-x
  engram snapshots restore state/20261002T010000Z-x --apply

Exit codes:
  0   ok, or preview shown
  2   usage error (unknown action or option)
  11  failed: no such backup, ambiguous name, target exists, lock busy, or
      restoring this backup kind is not supported yet
  14  restore --apply refused: an operation journal is open (engram repair);
      name/kind errors (11) are reported first, the lock (11) is taken after

See also:
  engram tidy      removes expired, unpinned backups
  engram repair    repairs the current Python/venv environment
```

### Removal

#### engram reset

```text
engram reset - delete personal AI data (start over, keep the programs)

Usage: engram reset [--apply] [--dry-run] [--yes|-y]

Description:
  Deletes only portable files covered by a verified safety snapshot in
  _sys/data/backups/safety_pre_reset_*.zip. Credentials, secrets, uncovered
  .engram/ files and workspace/ stay. Discovered extra dotfolders use the
  same exclusions. It previews by default. With --apply it asks for
  confirmation, writes and verifies the snapshot, then deletes its files.
  It refuses while a managed AI CLI is running.
  Undo: engram restore <that snapshot> --apply.

Options:
  --apply          Actually delete (default: off, preview only)
  --dry-run        Preview only; wins over --apply (default: on)
  --yes, -y        Skip the [y/N] prompt (default: ask)
  -h, --help, /?   Show this help (default: off)

Examples:
  engram reset
  engram reset --apply
  engram reset --apply --yes

Exit codes:
  0   reset done, or preview shown
  1   refused (an AI CLI is running), safety snapshot verification failed,
      or deletion failed
  2   usage error
  3   declined at a prompt
  14  an interrupted environment operation blocks Engram (run: engram repair)

See also:
  engram backup      make your own archive first
  engram restore     undo with the safety snapshot
  engram uninstall   remove the programs
```

#### engram uninstall

```text
engram uninstall - Safe, allowlist-based uninstaller for Engram

Usage: engram uninstall [--yes|-y] [--purge-data] [--dry-run] [--apply]

Description:
  Removes Engram's own files by allowlist and undoes its registry entries.
  Your data stays: .engram/ (AI settings and credentials) and workspace/ are
  kept unless --purge-data. Instead of dry-run plus --apply, uninstall lists
  what it will remove and keep, then asks "[y/N]"; --dry-run stops after the
  list. --purge-data additionally asks you to type the folder name, even with
  --yes. It refuses if a link under a target points outside the folder. The
  actual deletion is done by a helper that waits for Engram to exit.
  Optional package recovery state blocks uninstall before files are removed.
  Run 'engram pack remove NAME' for each installed pack and keep or back up
  its data. Retained package state still blocks whole-core uninstall.
  Managed Python runtimes, locks and recovery files stay when detected.
  --apply is accepted for consistency with other verbs and changes nothing.

Options:
  --dry-run        Show what would be removed and kept, then stop (default:
                   off)
  --yes, -y        Skip the [y/N] prompt (default: ask)
  --purge-data     Also delete .engram/, workspace/ and discovered dotfolders
                   (default: off, data is kept)
  --apply          Accepted, no effect (default: off)
  -h, --help, /?   Show this help (default: off)

Examples:
  engram uninstall --dry-run
  engram uninstall
  engram uninstall --yes
  engram uninstall --purge-data

Exit codes:
  0   handed off to the removal helper, or dry-run shown
  1   refused or failed before hand-off
  2   usage error (unknown option)
  3   declined at a prompt
  14  an interrupted environment operation blocks Engram (run: engram repair)

See also:
  engram backup   save your data first
  engram reset    delete personal data but keep the programs
```

## The `_old` cleanup workflow

When Engram replaces a runtime (Python, Node.js, Git, VS Code, ...) the previous copy can remain as
`_sys\env\<name>_old`. Normal `engram tidy` never touches those folders. You have two ways to deal with them:

1. **Gradual:** `engram tidy --adopt-legacy --apply` (or `engram tidy --apply --deep`) moves each structurally valid
   `_old` folder into the backup registry as a `legacy-old` backup. A later `engram tidy --apply` deletes it after
   14 days. `engram snapshots pin NAME` keeps one for good.
2. **Immediate:** `engram tidy --purge-legacy` previews every item with its size; `engram tidy --purge-legacy --apply`
   asks `[y/N]` (or use `--yes`), then adopts and deletes all `legacy-old` backups at once. Pinned entries and all
   other backup kinds are never touched. It refuses, and says why, while an operation journal is open (exit 14),
   while the environment lock is held, or if the running Python lives inside what it would delete (exit 11).
