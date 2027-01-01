# Operator flows and TUI specification

The screens below describe the target. See [the current pilot](README.md#try-the-pilot) for implemented commands. Manual examples below are guidance only. Do not paste them into an unreviewed environment. No automation in this package launches them.

## Inventory an installation

Run `engram apps inventory` for the current installation. To compare two installations and save a private JSON report to a new file in an existing folder, run `engram apps inventory --root ExampleA --root ExampleB --json --write-report components.json`.

The summary starts with future takeover candidates, holds, and unconfirmed top-level packages excluded from consideration. It groups the other environments by known and unknown owners, then shows package totals and scan limits. A matching npm peer stays with its recorded owner when its installed version changes. Use `--details` for component membership, evidence, and individual limits. Engram's temp and cache environments appear as one line with their count and observed size, and `--json` lists each environment.

Run inventory from your own Engram installation in the normal case. The offline scan skips links and private folders, imports or starts nothing from another inspected root, assumes paths stay stable during the scan, and writes only an explicitly requested report.

The [filesystem scan](../../../_sys/core/apps_inventory_scan.py) supplies observed paths and bounded reads. The [environment inventory](../../../_sys/core/apps_environments.py) uses package-root evidence, interpreter records, and owner records to assess candidates.

## Manage a Python environment

1. Open PowerShell or Command Prompt in your project folder with `engram` on `PATH`. These examples use the independently owned `ExampleVenv`, the `example-main` package with a `hello` entry point, and the `reviewed-wheels` directory. Engram resolves relative paths from this folder. It accepts an exact full Python distribution with bundled pip or its own provisioned embedded Python and virtualenv. The scope name `main` belongs to the installation's `_sys/env/venv`.
2. Run `engram apps environment preview example --takeover ExampleVenv --index reviewed-wheels --write-plan takeover.json`. Your sources need exact wheels for every installed version, including installed bootstrap tools. Supply `--runtime ReviewedPython` for a full CPython installation outside Engram's registry. Omit `--index` to use pip's default HTTPS index with your proxy and CA settings. Engram accepts additional reviewed local wheels through `--wheel FILE`. A blocked preview exits with code 3, with the reason and next step on screen. Choose a new plan filename for each attempt.
3. Review the displayed package changes, requested set and notes. Check the “Removed” list for packages and entry points before approving. The plan names the adjacent evidence file by digest. Keep both files together and private. Run the printed `engram apps apply` command in PowerShell or Command Prompt. Launch with `engram apps run example:hello`. The child receives `VIRTUAL_ENV` and the Scripts directory first on `PATH`. `engram apps path example:hello` prints the launcher path. For takeover, use one `--direct NAME` per requested root, or `--direct "NAME[EXTRA]"` to record an extra. Other installed packages stay pinned.
4. Run `engram apps environment preview example --add example-helper --index reviewed-wheels --write-plan add.json` to add a package. When the wheel directory contains a newer version, run `engram apps environment preview example --update example-main --index reviewed-wheels --write-plan update.json`. Review and apply each plan. Repeat a package flag to specify more packages. Add and update from `original` use generation 1 as the package baseline.
5. Pip installs or upgrades by hand appear in the next preview under “Found by hand”. Run `engram apps environment preview example --adopt --index reviewed-wheels --write-plan adopt.json` to review those changes. If a package has no usable wheel for the selected Python, supply a reviewed wheel or run the printed command. If it previews a rollback, review and apply that plan. Then repeat the original preview with a fresh plan file. Managed launch refuses changes to approved files, names the affected package when it can, and offers adoption or rollback. Local files and edits in an older generation stay in its folder when a new generation is built.
6. Run `engram apps environment preview example --rollback 1 --write-plan rollback.json` to return to the first managed version offline. Use `--rollback original` with a fresh plan file to return to the original while its approved files and runtime match. Review and apply. If the embedded Python changes, run the doctor command `engram apps environment rebuild example` to preview rebuilding the affected generations while keeping the active selection. Rebuild uses retained wheels and can fetch missing wheels during preview. Use `--index reviewed-wheels` to keep preview offline and `--write-plan rebuild.json` to choose the plan filename. Review each generation and run the printed apply command. For a damaged retained full Python copy, rollback can use the verified base when its approved files still match.
7. If apply or rebuild is interrupted, run `engram apps recover resume` to continue or `engram apps recover rollback` to restore the previous selection. `engram repair --resume` and `engram repair --rollback` use the same journal. If recovery rollback reports packages installed after the switch, save and uninstall those packages from the named generation before retrying. Use a fresh preview if recovery reports missing approved inputs.
8. Run `engram apps environment list example` to see generations, unbound folders and previews with their sizes. After reviewing the unbound folders, run `engram apps environment clean-leftovers example` to remove unreferenced generation, input and temporary build folders. Cleanup prints the path of each folder kept because an installed package version has no retained copy. You can delete that folder by hand once you no longer need the named packages. Reclaim a preview with `engram apps environment discard-preview example PREVIEW-FOLDER`, using the folder name from `list`. Discarding staging invalidates plans that need it. To keep the files of an inactive generation while retiring it, review `engram apps environment retire example 2` and then repeat it with `--apply`. Finish using the folder before retiring it. A blocking file handle can make Windows refuse the rename.

If Engram reports a pending file exchange, close programs using the named files and run `engram repair --rollback` from a separate shell. Keep the journal and retained files until repair succeeds. If repair reports unexpected bytes, preserve them and inspect the named path before retrying. [Shared file exchange](DESIGN.md#shared-file-exchange)

### Manage the installation's main virtualenv

1. Run `engram apps environment preview main --takeover --index reviewed-wheels --write-plan main-takeover.json`. Review the provisioner declarations, user pins and any packages marked “Unknown wheel.” Applying the printed command records the venv as found and keeps exact bytes for packages without a matching wheel.
2. Use `--add example-helper`, `--update example-helper` or `--remove example-helper` with `preview main` and a new plan file. Keep `--index reviewed-wheels` for offline previews. If Windows reports a locked file, close programs using the named file, then retry the printed apply command from a separate shell. Package files change in the original venv, so existing interpreter and launcher paths still work.
3. Run `engram apps environment preview main --adopt --index reviewed-wheels --write-plan main-adopt.json` after using pip by hand. The preview names manual additions, removals and version changes. Review and apply to record them. `engram apps environment list main` reads the current and previous revisions and names staged previews. Use `engram apps environment discard-preview main PREVIEW-FOLDER` once you no longer need a staged plan.
4. After the provisioner's package declarations change, run `engram apps environment preview main --write-plan main-update.json`. Review the package changes and retained user requirements, then run the printed `engram apps apply` command to approve that plan. Deploy and package maintenance direct you to this preview when their scope includes the adopted venv.
5. Run `engram apps environment preview main --undo --write-plan main-undo.json` to review exchanging the current and previous revisions offline. If Python or the provisioner requirements have changed, follow the printed `--restore-previous` preview and review the new resolution.
6. Run `engram apps environment preview main --repair --write-plan main-repair.json` to review missing and damaged owned files. Repair and reinstall list the paths they will add, restore, replace or remove, including affected caches for previously owned sources. Review the plan, then run its printed apply command. Preview and apply refuse shared ownership and name the path and both packages. If retained bytes are unavailable, repair skips that package and prints a `--reinstall PACKAGE` preview command. Reinstall uses a verified retained wheel when available. Otherwise, supply a reviewed wheel for the recorded version with `--wheel FILE`. After an interrupted exchange, use the recovery command printed by Engram.

If another Engram command is open and may be waiting for an answer, finish or close it before retrying.

## First-move decisions

Follow the [four-step guide](README.md#moving-from-a-standalone-installation). Reuse the existing screens. No wizard is required.

| Situation | Operator action | Stop condition |
|---|---|---|
| New portable tools only | Initialize the app runtime in an empty folder and choose tools. Skip import unless requested. | The plan requires an unavailable prerequisite or an unexpected system action. |
| Content or AI pack | Use full setup and review the signed pack list. Check a representative task before changing references. | A required runtime, approved payload or data restore is missing. |
| Existing custom setup | Preview a saved selection if useful. Inspect actual source folders separately. Close both copies before approved settings transfer. | Unmapped data, changed settings or an untested backup requires review. |
| Failed first launch after switch | Stop the new instance. Save current work independently. Return shortcuts and jobs to the old copy only when its data is safe to open. | Any running second writer or incompatible database requires owner recovery first. |

## Screens and interaction

| View | Shown | Action and next view |
|---|---|---|
| A • Discover | Root, host, offline status, detected apps and imported sets, bootstrap scope | Search or pick task, legacy kit, individual item or Updates |
| B • Compare | Task, current and candidate pins, P/C/S/M/D, disk cost, blockers, data location, ABI and task differences | Space toggles an app. Enter opens its details. A changes the default for this task. Keep installed alternatives. |
| C • Dependencies | Explicit vs inferred selections, reason paths, affected installed apps, optional feature toggles | D opens reverse dependencies. Removing a required item offers remove dependents or cancel. |
| D • Review | Portable, data, system download, manual and blocked lists. Show total known bytes and unknown count. Show origin, digest, host effects, prior generation and rollback limits. | Enter previews the next group. Confirm a named scope separately. No default approval. |
| E • Apply | Current ID, progress and verification stage, cancellation boundary and receipt | Cancel between steps. Inside a switch finish commit or recovery. System and manual rows remain pending. |
| F • Verify | Installed, configured, feature readiness, pending reboot, repair options | Recheck after user action. Export redacted receipts. Never report partial success as complete. |

Keep / for search, arrows and PageUp/PageDown for navigation, Space for toggle, Tab for panel, ? for help, Esc for back, Q for exit. Default destructive choice is cancel. Offer numbered line mode for narrow terminals and assistive devices, page details on demand below 100 columns. Preserve Korean glyph widths, decode paths with Windows native APIs, encode exports as UTF-8. Use labels as well as color. Avoid terminal escape injection in untrusted titles. A noninteractive invocation prints help or JSON and cannot prompt silently.

**Worked example.** Select Korean page OCR on a PC with only embedded Python, no Tesseract and no inspection. Review shows py312 → contentflow, poppler, tessdata-kor, the Tesseract handoff and a required inspection for the selected PDF. The embedded 3.15 does not satisfy py312. Offer an existing matching inspection or a compatible manual MarkItDown GC guide. Ask whether to stage the eligible subset separately. Choosing portable-only removes the EXE action and offers a verified existing local tree if available. Count OCR as blocked until all checks pass. Selecting English later retains Korean data.

**Worked update.** A migrated fd MSVC and yq ZIP already satisfy an old kit. Show variant differences before selecting GNU and standalone EXE. Keep old paths bound until approved alias and argument checks. A changed jq filter result blocks activation for that consumer. If a plan for another PC contains agy, state clearly that its user profile does not travel.

## Windows installer delivery

| Product | Legacy source status | Required promotion evidence | Existing-folder alternative |
|---|---|---|---|
| Tesseract 5.5.6 | ContentFlow links to an EXE with no trusted digest | Pin exact Windows build, publisher, size, SHA-256, redistribution decision and exit mapping | Imported exe, DLLs, required traineddata and synthetic page |
| eSpeak NG 1.52.0 | MSI link, digest missing | Pin package architecture, identity, signer, size and digest | Explicit extracted image containing voice tree with voice-digest |
| LibreOffice 26.8.4 | Directory link only | Resolve exact x64 installer independently, admit publisher, byte count, digest and version | Portable distribution as separate candidate after license, profile and relocation checks |
| Driver, VC runtime, Office, Windows feature or database | Host-dependent | Detect condition and show vendor or organization handoff. No universal download | Never bind a guessed file from PATH |

The legacy link records were GUIDE_ONLY. The pilot separately pins three exact files for manual staging with SHA-256 and byte count. Assisted execution remains unavailable. The following requirements apply before promoting any candidate to that route. Show the catalog origin from the shipped app catalog and open the vendor page only on explicit request. Allow a user-supplied path for detection. User-supplied bytes do not become trusted because a local digest was computed. For future admission maintain a reviewed release entry with exact product, variant, filename, immutable bytes/digest, public download terms, expected signer or reviewed exception, probe, exit rules and allowed OS builds. Without that evidence prohibit assisted execution. Never bundle paid or restricted installers.

1. **Stage only** checks availability, target and cap, downloads into temporary storage or imports a matching local file, verifies bytes and required signature, then atomically saves under the separate system cache. Show path, source, version, publisher, digest, size and restart risk. No process starts. Default action is reveal folder.
2. **Direct** lets the user run the file separately. **Assisted** requires a fresh interactive ticket for one exact artifact after seeing its implications. Bind it to root, host, user session, plan digest and installer digest. Proposed expiry is ten minutes or first use. Re-verify the regular file and signer just before opening. Reject replacement, stale state or unsafe directory ownership. Open the Windows installer UI through the supported OS file handler or fixed MSI UI route. No catalog-supplied command line, hidden flags, automatic UAC answer, silent install, service activation or forced reboot. Hand off elevation to Windows. When exit observation is unreliable preserve pending state.
3. MSI 0 goes to reprobe, 1602 to cancelled, 3010 to reboot required, 1641 to restart initiated. Other codes fail pending diagnosis. EXE mappings are vendor-specific. Never apply MSI meanings to unknown EXEs. On uncertain interruption first re-detect. Do not relaunch automatically. Verify package identity, version, architecture, selected path and dependent canary after completion or restart. Distinguish STAGED, AWAITING_USER, REBOOT_PENDING, EXTERNAL_VERIFIED, FEATURE_READY and UNCONFIRMED. Update uses the same flow with existing-version checks. The previous installer is evidence, never a promise of downgrade. Removal detaches the binding and offers Windows settings separately.

## Human-managed package guide

Use dedicated paths under a user-chosen portable work root outside signed PROGRAM trees. Keep the old environment until the new one passes the application's own smoke. Select full managed CPython, never assume bootstrap Python has venv. Use PowerShell session variables for process-local caches. Do not carry over old venv files after moving drives.

```powershell
# Set $Python to an approved full python.exe and $Work to a fresh project directory.
$env:PIP_CACHE_DIR = Join-Path $Work 'cache-pip'
$env:npm_config_cache = Join-Path $Work 'cache-npm'
& $Python -m venv (Join-Path $Work 'venv')
$Py = Join-Path $Work 'venv/Scripts/python.exe'
# Use only a reviewed, fully hashed lock and matching local wheelhouse.
& $Py -m pip install --no-index --find-links $Wheelhouse --require-hashes -r $Lock
& $Py -m pip check
& $Py -m pip list
```

If a lock is absent, show the upstream instructions and label the environment manually resolved. Do not fabricate a lock or treat pip freeze as a hash lock. For an exploratory manual install the user can choose one reviewed package in a fresh venv, e.g. `& $Py -m pip install 'markitdown-gc==0.3.12'`. Dependencies may resolve online. Check `markitdown-gc --help` for the PDF inspection flag. In a **different** venv check `& $Py -c "import faster_whisper"` after installing the selected compatible build. For PeerHub follow its own guide in its own environment. Hindsight uses a separately recovered and reviewed CPython 3.14.10 wheelhouse and lock under ContentFlow packs/ai/validation. The AI dependency probe does not certify database operation. PostgreSQL and pgvector stay with the operator.

For Node use the selected Engram node.exe and its matching npm.cmd, each project in its own fresh directory. With reviewed package.json and package-lock.json for the chosen version, run from that directory:

```powershell
& $Node --version
& $Npm --version
& $Npm ci --ignore-scripts --no-audit --no-fund
& $Npm ls --depth=0
```

This first pass excludes lifecycle scripts and may leave browser or native assets missing. Review such requirements before any user-enabled rebuild. No global npm install. For Mermaid CLI select @mermaid-js/mermaid-cli 12.2.0 in the reviewed project and verify local node_modules/.bin/mmdc.cmd, browser availability and cache location. Use a matching runtime and reviewed lock for each optional agent. Keep agent configuration, caches and models separate. For each update review the new lock, rebuild next to the old environment, run the version and functional probes, switch only that binding, and keep the old environment for rollback. Manual completion is confirmed by recheck, never by an unchecked checkbox.

## External reference points

- [Windows Installer outcomes](https://learn.microsoft.com/en-us/windows/win32/msi/error-codes) and [VC redistributable platforms](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist)
- [VS Code portable data](https://code.visualstudio.com/docs/setup/portable), [Everything installation](https://www.voidtools.com/support/everything/installing_everything/), [LibreOffice Portable](https://www.libreoffice.org/download/portable-versions/)
- [Ollama Windows standalone](https://docs.ollama.com/windows), [Python venv](https://docs.python.org/3/library/venv.html), [npm ci](https://docs.npmjs.com/cli/v11/commands/npm-ci/)

These sources explain product behavior. They do not verify the pinned files. Exact source metadata and repository-specific checks live in [the shipped app catalog](../../../_sys/defaults/apps.json) and [the evidence record](README.md#local-evidence-from-2026-12-13).
