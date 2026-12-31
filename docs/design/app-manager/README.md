# App Manager pilot

Use this branch in a disposable Windows x64 Engram folder. See [source recovery decisions](DELIVERY.md#source-decisions-on-december-29). Production releases and repository actions still need separate approval. Track Windows host qualification in [draft PR 199](https://github.com/greatgc-flow/Engram/pull/199). The design score measures preparation for TDD only.

## Moving from a standalone installation

Proposed default for the first integrated release. Use a separate empty folder and keep the original installation intact. Today this is a disposable pilot only. **For 3.13.2, use manual ZIP installation for missing Lite packs.** A plain `pack install` without `--from` still contacts ContentFlow and will fail if the original assets disappear. Keep installed packs intact. Use the [Engram mirror](#get-the-3132-packs-without-a-local-kit) or matching [local ZIPs](#recover-missing-zips-on-engram-3132). Never edit the signed catalog, trust files or URLs.

1. **Save your work.** Close apps and stop background writers. Back up documents, custom tool roots, settings, kit files and application data outside both installations. For databases use a supported export and test restore. Keep secrets and private models local. Check space for both copies.
2. **Install fresh.** Verify the new distribution, extract it to an empty folder and run its own launcher from that folder. For portable tools follow [Try the pilot](#try-the-pilot). For signed packs use [local pack media](#local-pack-media) or full setup and check `engram pack list`. Do not copy runtime folders, virtual environments, registries or old executables. Leave system installers and manual pip/npm projects under their existing owners.
3. **Restore only what you need.** Pick tools again or [reuse a selection](#bring-an-existing-selection-into-engram). Preview settings before importing them. Restore data into the new application using its supported procedure. Keep the old copy unchanged. A fresh folder does not automatically inherit pack data.
4. **Test and switch.** Start from the new folder with old tools and download locations unavailable. Check a real sample, settings after restart and the command paths used by shortcuts or jobs. Switch those references only after the checks pass. If a check fails, stop the new copy and return to the old launcher. Preserve any newer work separately before switching back. Never run both against the same writable data.

### Switching shortcuts and scripts

Record the current target, arguments, working directory and data location for each shortcut and job. Keep a copy of each original launcher. Pause scheduled writers. Try the new launcher from a separate working folder with a copy of a document. Check any explicit `ENGRAM_SYS_DIR` override in that caller. A stale absolute override can still select the old installation.

Point callers at the stable launcher, for example `"D:\Engram New\engram.cmd" apps run notepad++` or `"D:\Engram New\engram.cmd" apps run pandoc -- "input.md" -t html`. Use `apps path` to inspect the active executable. Do not hard-code its generation directory. Verify the working folder, preferences, exit code and sample result again after a normal update.

If launch fails, pause the job, save new edits outside both roots and close all writers. Verify the saved copy. Restore the prior caller targets with their own data, then check the previous launcher on a copy. Keep the new edits and the failed installation for reconciliation. Do not open a newer database with an older program without a compatible export.

### Recover Aegis with the original PortaKit installer

To recover original sources without GitHub, verify the external recovery ZIP digest in the [delivery record](DELIVERY.md#december-29-release-review). Extract the public kit to a fresh directory and run the following there with Git and Python 3.11 or later. Stop on any error. Choose new destinations. Run only the archive command for the version you need.

```bat
python -I -B verify.py
git clone --mirror portakit.bundle portakit-restored.git
git -C portakit-restored.git archive --format=zip --prefix=portakit-0.3.0/ -o ../portakit-0.3.0.zip v0.3.0
git -C portakit-restored.git archive --format=zip --prefix=portakit-3597bbc2/ -o ../portakit-3597bbc2.zip 3597bbc21ff354253712fcf4f8d6d70754400873
```

The released v0.3.0 catalog has 19 tools and does not include Aegis. The later snapshot includes the installer, catalog and the Aegis ZIP under `assets\aegis`. Keep settings, saved toolsets, plugins and any live installation separate.

The PortaKit snapshot at 3597bbc2 can install Aegis from a local archive. Save the [Engram copy](https://raw.githubusercontent.com/greatgc-flow/Engram/2df999bd95ceb51be400212e7624a6b80fa861e1/packs/aegis/Aegis-4.1.0-ps2.zip) without extracting it. In Command Prompt, from the folder containing the matching `portakit.py` and `catalog.json`, check the file.

```bat
certutil -hashfile "D:\Review\Aegis-4.1.0-ps2.zip" SHA256
```

Continue only if the digest is `26f955a833ebbb6b0e32c685deb35355c293e0b3fb0c68ffbfd8d11bbc77e2dc`. Use Python 3.11 or later and a new, empty destination.

```bat
python -I -B portakit.py --archive "D:\Review\Aegis-4.1.0-ps2.zip" install aegis --root "D:\New Portable"
```

Disconnect the media. Check `aegis\Start-Aegis.cmd` on the intended desktop before changing a shortcut. Preserve existing profiles and data separately. The isolated CI check loads the library without moving windows.

### Get the 3.13.2 packs without a local kit

For an installed 3.13.2 client with managed Python 3.12 and no local pack ZIP, download the [pinned Engram archive](https://raw.githubusercontent.com/greatgc-flow/Engram/6340c7ba536a1854c27f138aa8050e37cd87fc0d/packs/recovery/releases.zip) on a connected computer. No checkout, builder or signing key is needed. The download is a public recovery copy. Keep the installed client's signed catalog and trust files unchanged.

In PowerShell, choose a new folder outside Engram. Run the block together. Stop on any error.

```powershell
$folder = 'D:\Engram Rescue'
$zip = Join-Path $folder 'releases.zip'
$url = 'https://raw.githubusercontent.com/greatgc-flow/Engram/6340c7ba536a1854c27f138aa8050e37cd87fc0d/packs/recovery/releases.zip'
$expected = 'e36457d0793c7fc0966b9b42f50f805317475d96af03ef73fb0641a5b120fa16'
New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
curl.exe -fsSL --retry 2 $url -o $zip
if ($LASTEXITCODE -ne 0 -or (Get-FileHash $zip -Algorithm SHA256 -ErrorAction Stop).Hash -ne $expected) {
    throw 'Stop. The Engram recovery download is missing or damaged.'
}
Expand-Archive -LiteralPath $zip -DestinationPath (Join-Path $folder 'releases') -ErrorAction Stop
```

The verified public backup also contains the same `releases.zip`. If transferring the ZIP to another computer, verify the digest again there before extracting it into the new `releases` folder. Leave the pack ZIPs intact. This route already creates the `releases` folder and has no kit README. Continue at **Switch to the installed 3.13.2 folder** below. Use only ContentFlow 0.2.1 and AI 0.1.0 with the original sequence 3 catalog. Ignore older releases.

### Recover missing ZIPs on Engram 3.13.2

Use this pilot route for **absent** Lite packs on a working Engram 3.13.2 installation with managed Python 3.12. Keep installed packs and user data intact. The kit does not install Python or replace Engram.

Compare the outer ZIP's SHA-256 with the digest provided separately by its maintainer. Extract it once to a new folder outside Engram, for example `D:\Engram Rescue`. The README and `releases` folder must be directly inside that folder. Leave the two inner ZIPs intact. Adjust the paths below if needed. Use Command Prompt.

Switch to the **installed 3.13.2 folder**. Clear any shell override pointing at a different installation. Check the list first. Verify each required ZIP before installing anything. Stop on any error and keep the existing catalog and trust files.

```bat
set "ENGRAM_SYS_DIR="
.\engram.cmd pack list
.\engram.cmd pack install contentflow --from "D:\Engram Rescue\releases\contentflow-v0.2.1\contentflow-0.2.1.zip" --verify-only
.\engram.cmd pack install ai --from "D:\Engram Rescue\releases\ai-v0.1.0\ai-0.1.0.zip" --verify-only
```

Run only the lines for missing packs and confirm each prompt. Version 3.13.2 takes an explicit local path and rejects the newer `--offline` flag for pack installation.

```bat
.\engram.cmd pack install contentflow --from "D:\Engram Rescue\releases\contentflow-v0.2.1\contentflow-0.2.1.zip"
.\engram.cmd pack install ai --from "D:\Engram Rescue\releases\ai-v0.1.0\ai-0.1.0.zip"
.\engram.cmd pack list
```

Disconnect the recovery media. For ContentFlow run **bin\contentflow.cmd brief preview --json**. For AI run **bin\engram-ai.cmd --version**. Keep the media until the installed packs work.

### Prepare rescue media from source

The preceding recovery section is embedded in the pinned 3.13.2 kit. Keep its bytes stable. In a partial installation, verify and install only the absent pack. Rehearse both starting states in separate roots.

The 3.13.2 distribution does not include the recovery export. A maintainer can build the standalone kit in a reviewed Engram checkout without contacting the original pack host. Use a new output path. Supply the printed SHA-256 separately. Recipients need only the kit and the prerequisites above.

```bat
python -I -B packs\restore_sources.py "D:\Engram-3.13.2-Lite-Rescue.zip" --rescue-3132
```

To exercise an actual copy of the pinned rescue ZIP on the [Windows Docker host](#rehearse-a-clean-offline-selection), run

```bat
python -I -B tools\feasibility\windows_pack_recovery.py --disconnected --rescue-kit "D:\Review\Engram-3.13.2-Lite-Rescue.zip"
```

The preparation host still downloads the published client and prepares pilot inputs. Require `rescue_kit` to be `supplied` and compare `rescue_sha256` with the reviewed record. A mismatch stops preparation. Both partial installation orders use the received bytes. Keep the delivery reference and caller checks separately. Run the candidate test in a separate invocation.

For a local export of all historical release files, use `--releases-only` with a new directory instead.

### Rehearse a clean offline selection

On the preparation PC, use Python, Git and a clean checkout of the reviewed commit. Prepare [the five inputs](DELIVERY.md#prepare-the-unsigned-transition-offline) first. Choose a new output path outside the checkout.

```bat
python -I -B tools\feasibility\windows_pack_recovery.py --build-drill "D:\Review\pack-media" "D:\Review\Engram-drill.zip"
```

For the optional pip and virtual environment rehearsal, append `--with-bootstrap` to the build command on a connected Windows preparation PC with curl and pip. This downloads the reviewed PyPA script and 15 locked Windows wheels. The extended ZIP has 21 payloads. The default five-input build needs no network once the media is ready.

Record the printed revision and SHA-256 separately. To check repeatability, build again to another filename with the same commit, tools and inputs. The digests must match even if the files were copied at different times. The ZIP contains committed launcher and test code, shipped defaults, both Python archives, Pandoc and both Lite ZIPs. Keep this internal rehearsal separate from the 3.13.2 rescue kit.

On a disposable Windows x64 PC, disconnect networking and check the ZIP against the digest from the preparation PC. Stop on any mismatch. Extract to a short new local folder. From the extracted folder, use PowerShell under the host's script policy.

To verify the transferred inputs without installing them, run

```powershell
powershell.exe -NoProfile -NonInteractive -File .\tools\feasibility\offline_drill.ps1 -RequireDisconnected -VerifyOnly
```

Require exit code zero and the message `No installation.` The script checks and temporarily extracts the embedded Python engine, verifies the signed catalog and media, then removes its temporary engine. It does not install packs or run the sample. If any check fails, replace the reported files from the reviewed source and retry. This mode does not replace the outer ZIP hash check.

For the extended kit also require `Verified offline pip bootstrap and locked wheels`. If this line is absent, check that the extended kit was transferred intact. Stop before installation.

For the full rehearsal, omit `-VerifyOnly`. The extended kit runs a separate disposable runtime test after the Lite packs. Require `offline_snapshot_replay`, `offline_editable_replay` and `offline_wheel_bootstrap` to pass. This does not change manual pip or npm management.

```powershell
powershell.exe -NoProfile -NonInteractive -File .\tools\feasibility\offline_drill.ps1 -RequireDisconnected
```

No checkout, Git or preinstalled Python is needed on the test PC. The script verifies the embedded engine before starting it. The drill checks all five inputs, removes the managed runtime and one pack from a temporary copy and truncates the copied Pandoc ZIP. It requires all three problems in one failed check before creating the installation. It restores the files, installs the apps engine, Pandoc and both Lite packs, then moves the copied media away before launch and conversion. Look for `public_pack_commands` and `offline_conversion` with result `PASS`. Require `offline_pack_launcher` as well. The drill runs the same offline setup commands as a fresh user. The temporary installation is discarded. Preserve the exit status, console result and independent network observation locally. For a lasting installation use a separate empty folder and the following pack procedure.

With an existing checkout and Python, use `python -I -B tools\feasibility\windows_pack_recovery.py --offline-media "D:\Review\pack-media"` to exercise just the inner rehearsal.

For an automated rehearsal on a Windows Server 2022 runner with Docker in Windows container mode, use the following command from the reviewed checkout. The preparation host needs Python, Git and network access. Only the guest runs disconnected.

```bat
python -I -B tools\feasibility\windows_pack_recovery.py --disconnected
```

The [isolation checks](DELIVERY.md#disconnected-windows-drill) require a read-only kit, no guest networking and a short temporary path. A missing Docker engine or failed container stops the command. There is no retry on the connected host.

### Test a delivered portable ZIP

On a clean Windows x64 host, block the original repositories and retain network observations. Use a trusted checkout, an independently reviewed ZIP digest and a separate [updated installation](DELIVERY.md#compare-the-delivered-channels). Set `CANDIDATE_SHA256` in Command Prompt. This exercise executes the approved candidate in a temporary directory.

```bat
python -I -B tools\feasibility\windows_pack_recovery.py --clean-install --candidate "D:\Review\portable.zip" --sha256 "%CANDIDATE_SHA256%" --updated "D:\Updated"
```

Require `portable_manifest`, both channel checks, five staged downloads and `clean_install` with the same digest. The reviewed checker stages the downloads. The installer uses only that media in a second empty extraction. The temporary installation is discarded. Downloads are discarded by default. To reuse the same verified inputs for the disconnected test, append `--stage-media "D:\Review\candidate-media"` to the clean installation command. Choose a new directory outside the reviewed trees. Require `media_retained` to be true and `clean_install` to pass before continuing. A staged directory alone proves no installation. The command cannot establish host cleanliness or enforce the external network block. Sequence 3 is ineligible.

The default Docker run builds a disposable pilot ZIP. To test a delivered candidate, first [compare the installed and updated channels](DELIVERY.md#compare-the-delivered-channels) and [prepare the five matching inputs](DELIVERY.md#stage-independent-release-media). Skip the separate download step if the clean run retained those inputs. Use the reviewed commit, a trusted candidate digest obtained independently and a locally available Server Core image. Run from Command Prompt with `CANDIDATE_SHA256` set to the reviewed 64 hex digits.

```bat
python -I -B tools\feasibility\windows_pack_recovery.py --disconnected --candidate "D:\Review\portable.zip" --sha256 "%CANDIDATE_SHA256%" --media "D:\Review\candidate-media"
```

This mode uses existing media and skips the separate 3.13.2 downloads and pip rehearsal. Require the same `candidate_sha256` at staging and `fresh_portable_extraction`. Require two `offline_candidate` results marked `independent`, one per guest. Each guest compares the complete release manifest and the delivered launcher, pack policy and bootstrap files with the trusted kit before setup. Check both Lite commands and the converted sample after removing the copied media. Keep the logs with the release evidence.

On a separate disconnected Windows PC, put the verified portable ZIP beside the extracted kit's `engram.cmd` as `candidate.zip`. Pass `-CandidateSha256` followed by the independently reviewed digest to **both** PowerShell commands above. The ordinary kit without a candidate only tests the committed files. Stop if the candidate hash is missing or different.

### Local pack media

Use the following commands with this development branch. For 3.13.2 use the preceding procedure.

Once the independently signed release is available, [stage the five verified inputs](DELIVERY.md#stage-independent-release-media) on the preparation host. The current sequence 3 is ineligible.

For a fresh installation of **both** Lite packs, check the copied media before installing either pack. Check the media on the preparation host in the reviewed development checkout. Use the [media preparation steps](DELIVERY.md#prepare-the-unsigned-transition-offline) for the same revision. ContentFlow requires managed Python 3.12 and AI can share it.

```bat
python -I -B tools\release\pack_catalog.py check-media --root . --media "D:\Review\pack-media"
```

Stop on any error. The check lists missing or damaged files together using paths relative to the kit. Replace each listed file from the reviewed source and repeat the check. After verification, use one of these paths on Windows x64.

- **Existing full setup**. Skip the next block. Keep your installation ID and runtime.
- **New offline apps and packs folder**. Extract the matching portable distribution into an empty folder. From that folder copy the one matching embedded ZIP from the verified kit. Adjust the path and version to the shipped Python declaration. Confirm the apps prompt and stop on any error.

```bat
if not exist "_sys\data\setup-files" mkdir "_sys\data\setup-files"
copy /-Y "D:\Review\pack-media\python\python-3.15.3-embed-amd64.zip" "_sys\data\setup-files\"
.\engram.cmd apps init --offline
.\engram.cmd apps enable-packs --offline
```

`engram apps enable-packs --offline` checks the pinned ZIP again, creates a separate pack launcher and records a fresh installation ID. It leaves pip, npm, tools and system setup untouched. Repeating it preserves the ID. Use this folder for `apps`, `python` and `pack`. For a full development environment use another folder. Keep existing installations intact.

For either path, run the following command from the intended Engram folder if managed Python 3.12 is absent.

```bat
engram python install 3.12 --offline --cache-dir "D:\Review\pack-media\python" --yes
```

If the command reports `MISSING_CACHE`, copy the named managed Python archive into the folder passed to `--cache-dir`. Keep the filename intact and retry the same offline command. The embedded Python ZIP is a separate input.

With a pack launcher and compatible managed Python available, the following commands use separately supplied, reviewed ZIPs. The paths refer to [prepared local media](DELIVERY.md#prepare-the-unsigned-transition-offline) for the sequence 3 catalog. Choose only the packs you need. Use the signed catalog shipped with the client and keep the unsigned draft outside the installation.

```bat
engram pack install contentflow --offline --from "D:\Review\pack-media\releases\contentflow-v0.2.1\contentflow-0.2.1.zip"
engram pack install ai --offline --from "D:\Review\pack-media\releases\ai-v0.1.0\ai-0.1.0.zip"
engram pack list
```

See the [release decision and evidence](DELIVERY.md#reinstall-first-transition). No step removes the old installation.

## Try the pilot

Start with `engram apps --help`. Help works before setup. On a fresh Windows x64 folder run `engram apps init`. Read the scope and type `y` to prepare only the pinned embedded Python in `_sys/env/apps-python`. It uses the shipped Python declaration, checks the archive SHA-256 and tests the catalog before publishing. No pip packages, other apps, services or shell integration are installed. A full installation already provides a suitable engine and takes precedence.

For disconnected setup place the matching `python-VERSION-embed-amd64.zip` from the shipped `_sys/defaults/runtimes.json` declaration under `_sys/data/setup-files` and use `engram apps init --offline`. If the ZIP is missing, copy it to the path shown and repeat the command. If the checksum differs, move the suspect ZIP aside first. Verify the replacement against the shipped SHA-256 before retrying. No app engine is activated on either failure or when you decline the prompt. This prepares the picker and file installer only. For a fresh, limited pack installation follow [local pack media](#local-pack-media). For the full development environment run plain `engram` before opting into the limited pack installation.

The following commands preview the catalog and dependencies.

```bat
engram apps list
engram apps why notepad++
engram apps plan --add @editor --choose editor=notepad++
engram apps plan --feature ocr-ko --portable-only
engram apps plan --add pk.portable-productivity
engram apps plan --add pandoc --write-plan pandoc.json
```

The 28 PortaKit selectors include 12 profiles, six legacy aliases and ten
categories. Use `engram apps plan --add pk.files` or enter `:pk.files` in
the picker. Other categories are `pk.text`, `pk.structured-data`, `pk.network`,
`pk.development` and `pk.automation`. The original empty groups `pk.system`,
`pk.security`, `pk.documents` and `pk.transfer` select nothing. Aegis adds a
Windows PowerShell prerequisite. Conditional and manual routes keep their
existing review requirements.

Use `engram apps` for the keyboard menu or `engram apps --update` for a pin change. Enter a number to toggle an item, `/text` to filter, `n` or `p` to page, `?2` to inspect the second row and `?` to show task names. Toggle a task with `:ocr-ko`, a kit with `:pk.nw` or an alternative group with `:@editor`. Rows marked `+` are required by another selection. Toggling a required row lists the selections that depend on it. Press Enter to keep them or type `REMOVE` to deselect them together. Type `back` or send Escape to clear a filter or page without losing edits. Repeat at the top to cancel. Enter previews the plan. Cancel with `q` at selection or decline the confirmation. If a mixed selection cannot run, type `FILES` to request a second preview of independent, directly selected files. No blocked parent implicitly promotes its prerequisites. Type `APPLY` only after reviewing the resulting scope.

Browse a kit without selecting it with `/@pk.text`. Narrow that list with `/@pk.text ripgrep` and toggle individual rows by number. Use `none` to clear all pending item and task selections, including hidden ones, while keeping the filter. This leaves installed files and the original profile untouched. Pressing Enter with no selection stays in the picker.

Filter by route with `/@P` for portable, `/@C` for conditional, `/@S` for system installers, `/@D` for data or `/@M` for manual tools. Add search text after a space, for example `/@M mermaid`. Use `/@selected` to review selected rows and resolved dependencies. Filters only change the view. Hidden selections remain in the plan. Use `?2` to inspect the catalog version, owner, check instructions, dependencies and alternatives without running a probe.

In `engram apps --update`, use `/@installed` for managed files and plugins or `/@updates` for entries whose active reference differs from the local catalog. Try `/@updates pandoc`. A changed reference can mean a different build at the same version. When changing Notepad++, select the active plugins you want to keep alongside the editor. The filter flags these even if their own version is unchanged. It selects nothing automatically. The menu reads the registry. Planning verifies files before approval. Use the existing owners for core tools, signed packs, system installers and manual packages.

The preview and exported `feature_guidance` show requirements for explicitly selected features. Regenerate old plans before approval. For OCR, supply a complete inspection matching the PDF hash if the inspection command is unavailable. The speech adapter checks 16 kHz audio and the whisper.cpp GGML file signature before invoking the engine. The signature screens out other formats such as GGUF. It does not validate model weights or prove transcription quality. Office comparisons still require separate live checks per application.

For scripted changes, inspect the exported JSON and use `engram apps apply --plan pandoc.json --approve DIGEST`, replacing DIGEST with the reviewed SHA-256. Any change to inputs, host binding, root or registry requires a fresh preview. Query `engram apps path pandoc` and `engram apps check --add pandoc`. Preview `--update`, `--rollback` or `--remove` with `plan --add pandoc` and a new output filename. Update uses the selected **catalog pin**. Existing Engram tools continue to use their own update command.

Use `engram apps check` to review installed versions and consumer policies. The available column reports the provider's version or a shipped candidate. `--offline` skips availability lookups and `--all` includes absent catalogue tools. Use `--json` for full consumer keys, policies and reason codes. Exit 4 identifies an incomplete inspection. For the declaration format, see the [apps command reference](../../cli_reference.md#engram-apps).

| Route | Behavior in this branch |
|---|---|
| P, D | File-owned programs and data use a digest cache, per-generation files under `_sys/data/apps/programs`, and a journaled pointer in `_sys/data/state/apps/active.json`. Detach retains files. Changed program files and unknown extra files stop a switch for review. The Notepad++ policy below handles its settings and plugins. A hash match does not certify runtime portability. |
| S | `engram apps stage-system tesseract` downloads into a separate installer area. For a reviewed local input use `engram apps stage-system espeak-ng --offline --from espeak-ng.msi`. Exact byte length and SHA-256 are required. Check the publisher and version in Windows before running the file manually. Unknown mirrors require explicit local import. Engram never launches the installer or requests elevation. |
| C, H, I, M | Check host requirements, operator steps and optional capabilities. Explicit WinMerge and Everything file selections are supported with host warnings. Other conditional selections require review. For Python and Node projects see the [manual guide](OPERATOR.md#human-managed-package-guide). |
| Existing owners | Use the command printed in the preview for core tools, peer CLIs, managed Python and signed packs. Explicit pack checks and update previews consult the shipped verifier when a pack registry exists. A current registered runtime still needs package-specific validation. |

After staging, use `engram apps review-system espeak-ng` in an interactive Windows terminal. The dialog defaults to Cancel. OK opens only the verified installer folder. Check the publisher and run the installer yourself if appropriate. Review expires after ten minutes. A change of root, host, pin or file invalidates approval. No approval is saved. Both AWAITING_USER and CANCELLED return 9. Use `engram apps system-result espeak-ng` to resume without opening anything. Start a fresh review explicitly to try again.

After manual installation, run `engram apps check-system tesseract --from "C:\Program Files\Tesseract-OCR\tesseract.exe" --json`. This command executes the trusted installed program you specify. Check its publisher first. For espeak-ng select `espeak-ng.exe` and for libreoffice select `soffice.com`. The check requires the catalog version (optional numeric build suffix) plus an OCR language, an available voice and data directory, or conversion help respectively. EXTERNAL applies to this check only. UNCONFIRMED returns 3. No persistent binding, dependent activation, language-specific workflow or document conversion is implied.

Use `engram apps system-result espeak-ng --exit-code 3010` to record a manually observed MSI result. Omit the flag to inspect the pending state. Use `--from FILE` instead to recheck the trusted installed program. Exit 9 means pending, cancelled or unconfirmed. Only a fresh successful probe returns EXTERNAL. Reading the receipt later requires recheck. The receipt never satisfies a feature dependency. Run `engram apps detach-system espeak-ng` to remove only that local record. No installer, retry, reboot or OS uninstall is triggered. Keep pip and npm under [manual management](OPERATOR.md#human-managed-package-guide).

Use `engram apps check --feature compare-word --feature compare-visio` for separate COM registration checks. Missing or unknown registration blocks the affected format. A registered application still needs its own licensed document test. Plain text does not require Office.

Offline plans list missing managed payloads and installer cache entries together. Installer previews check both the staged location and the download cache by path and size. After cache cleanup a staged installer remains available for manual review. Staging and review verify the full digest. A changed staged file stops review. Core, Python and signed packs retain separate owner checks. A failed post-switch check with a clean rollback restores the previous selection. Close open applications and replan before retrying. Removal of shared managed Python reports registered environment owners across retained builds of that series. Reuse only verified caches. Avoid running legacy online commands when offline. An interrupted file swap requires the existing repair flow. Preserve any changed user files and both generations until recovery has been checked. For local-only additions, `engram apps list --overlay FILE --json` reads a schema 1 design catalog. New entries are restricted to guidance. Keep overlays and their exports outside tracked paths.

## Moving selections and preserving state

Use `engram apps plan --add @editor --choose editor=notepad++ --save-profile editor.json` and then `engram apps plan --profile editor.json --offline` at the destination. A selection carries requested IDs, features, choices and portable/offline switches. Unknown fields, operator overlays and destructive actions are rejected. Rebuild and approve a plan on the destination.

For `engram apps plan --add winmerge --add everything`, close both programs first. These conditional ZIPs require explicit IDs. Kit previews alone do not activate them. Strict portable mode excludes both. Verify INI mode and host writes before launch. Engram does not install Office or start an indexing service. WinMerge.ini, Everything.ini, Bookmarks.csv and Filters.csv are copied and hash-checked on update and rollback. Extra MergePlugins stay in the previous directory. New WinMerge releases must contain all four bundled Office scripts. Unknown files including index data outside these rules stop the change for manual review. VS Code retains its existing core owner, which can add a missing update.mode setting while preserving existing preferences.

To migrate settings after installing the managed application, close both copies and review the source directory first. Use only trusted configuration. Check absolute paths and any commands in shortcuts. This does not translate paths.

```bat
engram apps import-settings notepad++ --from "D:\Tools\notepad++"
engram apps import-settings notepad++ --from "D:\Tools\notepad++" --setting stylers.xml
engram apps import-settings notepad++ --from "D:\Tools\notepad++" --setting stylers.xml --approve DIGEST
```

The first command previews all supported files. The next two preview and apply only the editor styles. Use the digest from the second command. Repeat `--setting NAME` for each desired file, using the exact relative names from the preview. Omitting the option selects all supported source files, including sessions when present. A missing or unsupported selection stops the operation. Review the add, replace and keep lists before approval. The same operation supports winmerge and everything. The settings allowlist below applies. The copy excludes unknown files and external plugins. Existing managed settings absent at the source survive. The original and previous folders stay on disk. Back up the current settings separately because program rollback carries the current settings forward.

Close Notepad++ before changing versions. Updates and rollbacks copy current config.xml, session.xml, shortcuts.xml, langs.xml, stylers.xml, userDefineLang.xml and contextMenu.xml into a fresh program directory. Settings import, updates and rollback also preserve `plugins/Config/ComparePlus.ini` and `plugins/Config/JsonTools/JsonTools.ini`. Review these preferences before importing. Other untracked plugin files stay in the previous directory for manual compatibility review. An editor upgrade starts with the vendor plugins. Rolling back reconstructs the prior program files and carries the latest settings. The existing launcher does not close programs or guarantee live-write consistency. Keep old directories until reviewed.

To choose another provider in a terminal, run `engram apps plan --profile editor.json --choose editor --save-profile alternate.json`. Enter the displayed ID or press Enter to cancel. For scripts use `--choose editor=vscode`. Only the new profile is written. The original profile, installed editors and Windows file associations stay unchanged. Explicit dependencies such as the Notepad++ plugin host remain required.

Use `engram apps plan --add compareplus --add jsontools --write-plan plugins.json` for the two optional plugins or select either one. Review the editor dependency and the ZIP pins before approving. For a new plugin pin add `--update`. An offline plan needs verified cache entries. The pilot checks the main DLL, x64 PE format and six named exports for the pinned Notepad++ 8.7.5 pairing without loading code. A different editor pin requires new review. After apply, inspect `engram apps path compareplus` or `engram apps path jsontools`. Switching the editor publishes all selected changes together. Roll back the entire group via `engram apps plan --add notepad++ --rollback` when a previous generation exists. An initial installation has no predecessor. Plugin-specific settings in extra files stay in the old folder. Confirm the plugin menus and settings manually before retiring it.

For interrupted file operations use the original machine and root. Use `engram apps recover resume` or `engram apps recover rollback` for file transactions in either setup. Keep using `engram repair` for other owners. Recovery checks the root and machine name hash on new transactions. Older file transactions still roll back. A renamed machine or moved folder can prevent recovery. This binding is a drift check, not a unique machine identity.

## Bring an existing selection into Engram

For a saved PortaKit personal selection, pass the v1 or v2 JSON file itself. This works before installing the original tools. Keep the kit and its evidence log together. Use a new output filename outside the old tool tree.

```bat
engram apps import --from "D:\My kits\KIT.json" --dry-run
engram apps import --from "D:\My kits\KIT.json" --save-profile kit-selection.json --include-plugins
engram apps plan --profile kit-selection.json --offline
```

Omit `--include-plugins` to leave out editor add-ons. Compare `PIN_CHANGED` rows with the new plan before approving anything. The profile carries IDs only. The planner uses the current catalog and may add prerequisites. An empty offline cache produces an offline miss. Exit 3 means some choices need review, even if a profile was written. Research items, OS built-ins and tools that directly require an excluded choice stay out. Inspect the actual installation separately to check custom roots, files and settings.

After relocation or update, run `engram apps compare --from "D:\My kits\KIT.json" --json`. This checks every saved choice, including optional plugins, without launching programs. The selection field compares the historical lock with the catalog. The status field compares the verified active target with that catalog. A current replacement can show both PIN_CHANGED and CURRENT. OTHER_VERSION identifies a different managed build, including a rollback. NOT_INSTALLED, EXTERNAL_OWNER and excluded choices also require review. A matching plugin alone does not confirm host compatibility. For 7zip, both the GUI and CLI entries must resolve. Check file contents and settings separately using the original directory.

Point import at the directory containing .portakit-state.json or a ContentFlow tools directory containing ID/version/.contentflow-tool.json. Use the actual configured tools directory if the previous installation used an override. Inspection never runs or changes the old programs. Keep the original tree for rollback.

```bat
engram apps import --from D:\Portable --dry-run
engram apps import --from D:\ContentFlow\tools --save-profile selected.json
engram apps plan --profile selected.json --write-plan reviewed.json
engram apps apply --plan reviewed.json --approve DIGEST
```

To edit a selection in the keyboard picker, run `engram apps --profile selected.json --save-profile edited.json`. Use `/pandoc` to filter, a row number to toggle, `?` to list tasks and Enter to preview and save. Press `q` to cancel without writing. With `--save-profile` the picker never applies the plan. Use a new output name. A saved profile can still require manual work or missing downloads. To change a provider, add `--choose editor=vscode` and review any remaining explicit Notepad++ dependencies.

Before an editor update, check the named inactive plugins. They stay in the old generation. A rollback preview shows the stored version and the plugins it restores. Close the editor before switching. Recreate plans saved with earlier versions of the pilot.

For PortaKit, preview the detected Notepad++ plugins first. To include ComparePlus and JsonTools in the selection, run `engram apps import --from D:\Portable --save-profile selected.json --include-plugins` before planning. Without this flag the editor selection omits plugins. DETECTED means the expected x64 exports are present. Where individual installation records exist, their pins and file hashes must also match. Bundle installs may lack individual records. Detection does not authenticate legacy DLLs. Engram installs catalog packages only. Exit 3 with the flag means review the partial selection before continuing.

After installing the selection, close both copies. Run these checks separately for the two source roots.

```bat
engram apps compare --from D:\Portable
engram apps compare --from D:\ContentFlow\tools --json
```

Compare reads receipt-backed selections and verifies each managed generation. For every source file under an eligible tool directory it checks the same relative path and SHA-256. It skips the ContentFlow receipt itself. Review the counts for MISSING, CHANGED or UNTRACKED files. An untracked copy lacks a managed inventory entry and is outside the settings allowlist. Only known settings and the two supported Notepad++ plugins get individual labels. Extra filenames and file contents stay out of the report.

A plugin marked REVIEW can cause exit 3 even when all remaining files match. Check the original plugin receipt and any missing DLL. The import JSON omits the local program path. Use the explicit path command for local inspection.

For settings differences, preview `engram apps import-settings notepad++ --from D:\Portable\notepad++` or the corresponding application. For missing supported plugins, preview `engram apps plan --add compareplus` or `--add jsontools`. Review other files manually. Rerun compare after applying reviewed changes. Exit 3 indicates outstanding review, including different pins or external owners. Exit 0 covers source files in the reported directories only. It excludes destination-only files, unreceipted tools, registry state and live plugin behavior. Keep the original installation.

Save the profile outside the source folder. Replace DIGEST with the reviewed plan digest. The profile contains matching file IDs and selection options only. It creates no permanent host path binding. ContentFlow MATCH checks the current pin and receipt inventory against local bytes. For ZIPs the receipt cannot authenticate the original archive. PortaKit PIN_ONLY checks the package pin and expected file location. REVIEW_VARIANT and other unresolved rows require manual review. Exit 3 can accompany an exported partial selection. No automatic conversion of fd, jq or yq is performed.

Use `engram apps plan --update --add jq --from D:\Portable` for an explicit comparison of the PortaKit 1.7.1 receipt and the shipped jq-1.8.2 candidate. This is an owner handoff (exit 3). Run `engram update --check` and review the core update separately. Verify the selected executable with `where.exe jq` and `jq --version` before retiring old paths. No PATH change or adoption occurs. The fd ABI and yq layout differences remain manual.

To check original core or peer downloads, use `engram apps check --add sqlite --from sqlite.zip` or `engram apps check --add agy --from agy.exe`. Verification reads the catalog algorithm and supplied bytes only. A match does not indicate installation. Keep Claude, Codex and agy updates manual. Retain the prior installation and settings until the new version passes its own checks. Use the reviewed package-lock.json for the project that supplied the archive.

```bat
engram apps check --add codex --from codex.tgz --lock package-lock.json --offline
engram apps check --add claude --from claude.tgz --lock package-lock.json --offline
```

These read-only commands match the effective catalog package, version and URL to a direct node_modules entry in a version 2 or 3 npm lock. They compare the archive against its SHA-512 integrity. A missing or mismatched pin stops verification. MATCH covers only the supplied file. It cannot establish trust in the lock itself, qualify native dependencies or prove a working install. No npm or pip subprocess runs. Recreate saved plans after upgrading this pilot.

For manual pip packages, use a new full Python virtual environment per project. Check the interpreter and the reviewed hash lock, install with `python -m pip install --require-hashes -r requirements.txt` inside that environment and run `python -m pip check`. For a manual npm project, use a clean project copy with its reviewed package.json and package-lock.json. Review lifecycle scripts before running `npm ci` and check `npm ls --depth=0`. Test the application before switching launchers. Retain the old environment and user data for rollback.

Use `engram apps path pandoc --from D:\ContentFlow\tools` to inspect the matching external entry on demand. Without `--from`, path resolves the active Engram copy. Run `engram apps cache pandoc --from D:\Downloads\pandoc.zip` with the original pinned archive to prepare an offline plan. A raw file tool such as tessdata-kor can use the original data file. The cache command verifies the digest and never activates a program. Replan with `--offline` after populating the cache.

After activation use `engram apps run pandoc -- --version` or `engram apps run notepad++`. Run rechecks the active generation, starts its approved executable, waits in the calling directory and returns its exit code. Conditional programs can use host state. Check their runtime requirements first. Other owners, arbitrary external paths, installers, data and DLLs cannot be launched through this command. Existing third-party launchers and user settings remain under their previous owner until separately migrated.

For the full archive tools, select `7zip`. The plan includes the pinned
`7zr` extractor when needed. Use `engram apps run 7zip` for the file manager
and `engram apps run 7z -- t "my files.zip"` for the full command-line tool.
Use `engram apps path 7z` to resolve the active CLI after a move. The name
`7z` only selects an executable for path and run. Installation and updates
remain under `7zip`, and the standalone `7zr` has a narrower format set.

## Offline pack and model checks

Use a configured Engram folder and a current signed catalog. Preview before installing.

```bat
engram pack install contentflow --offline --dry-run
engram pack install ai --offline --dry-run
engram apps check --add contentflow --offline
engram apps verify-model primary --overlay D:\Config\stack.toml --from D:\Models
```

The offline pack command uses a verified cached ZIP or an explicit `--from PATH`. A missing pack or Python archive stops the operation. Supply the named Python archive in the indicated cache if a compatible managed interpreter is missing. The pack command previews the actual prerequisites. Remove `--dry-run` to confirm installation. A signed catalog with a stale sequence or expired trust cannot authorize installation.

For the current ContentFlow Lite release use the restored `releases/contentflow-v0.2.1/contentflow-0.2.1.zip` if the old download is unavailable. For an installed 0.2.0, close the app and preview `engram pack patch contentflow --from PATH --dry-run`. Remove `--dry-run` to approve the offline patch. Only this pack is affected. For 0.1.0, back up the data and use `engram pack install contentflow --verify-only --from PATH` with the approved ZIP. Only after successful verification close the app, run `engram pack remove contentflow`, then `engram pack install contentflow --offline --from PATH`. Inspect retained data. Keep the backup. This procedure requires a client with the corresponding commands.

The model check reads the primary or light tag and its manifest SHA-256 from the local stack. Point `--from` to the Ollama directory containing manifests and blobs. The command checks the configuration and each referenced layer locally without starting a service. Recheck hardware and inference separately after moving a model. JSON includes current logical CPU count, available RAM when observable and total referenced bytes. LOW flags immediate memory pressure. Neither a file match nor a RAM estimate certifies inference or GPU placement.

In a development checkout run `python -m engram_ai ollama check-model --stack PATH/stack.toml --role primary` from `packs/ai`. This reads only local service status and inventory over loopback. The server must report cloud features disabled and the selected digest must match. The command never sends a prompt. Tests use a loopback fixture. Hindsight dependency success covers imports and help only. Its CLI report test uses a simulated successful probe. These changes await a signed pack release.

## Migration rehearsal · 2026-12-14

Reconstruct the original public trees and four releases outside the working checkout. Use a new destination under an existing parent. This command reads the branch's [recovery archives](../../../packs/recovery) and requires no network, Git executable or installed application. Recovery tooling is intentionally excluded from the end-user distribution.

```text
python -I -B packs/restore_sources.py ../recovered
python -I -B packs/verify_archive.py ../recovered/releases
python -B packs/contentflow/tools/verify_pack_release.py ../recovered/releases/contentflow-v0.2.1
python -B packs/contentflow/tools/verify_pack_release.py ../recovered/releases/ai-v0.1.0
engram apps review-portakit D:\Tools\.portakit-state.json --json
```

For just the reviewed public pack files, choose a new destination and run the following from the Engram development checkout.

```bat
python -I -B packs/restore_sources.py --releases-only ..\rescue
python -I -B packs/verify_archive.py ..\rescue\releases
engram pack install contentflow --verify-only --from ..\rescue\releases\contentflow-v0.2.1\contentflow-0.2.1.zip
engram pack install ai --verify-only --from ..\rescue\releases\ai-v0.1.0\ai-0.1.0.zip
```

Use the ZIP matching the client's signed catalog. The sequence 3 example above verifies only. Review runtime prerequisites separately. Recovery rejects additions or changes outside the independent [20-file inventory](../../../packs/releases.json) before publishing the directory. T094 covers this exporter only. It is not a general release approval or inspection of private archives.

On Linux, the acquisition functions from main `1df915ac` and the branch at `7d9d077` were exercised against both original ZIPs. Main rejected replacement Engram URLs and the branch accepted them. With an empty cache and an unavailable source simulated at download, main failed. Explicit local supply and subsequent cache reuse succeeded for both clients. The branch's offline mode requested a local file without downloading. The catalog signature was checked separately using system OpenSSL. This rehearsal did not install the packs, sign a new catalog or demonstrate a rollout to existing clients. Keep both source URLs available.

The read-only comparison checks receipt versions, destinations and archive digests. It does not inspect live binaries or adopt directories. Code 0 means matching pins, 3 requires separate variant review and 4 means unknown or unverified entries. A synthetic receipt derived from all 20 original tool rows produced 17 matching pins and three differences. Review fd MSVC versus GNU, jq 1.7.1 versus jq-1.8.2 and the yq ZIP entry yq_windows_amd64.exe versus the standalone yq.exe. No switch occurs.

| Snapshot | Recovery evidence | Remaining dependency |
|---|---|---|
| ContentFlow | 213 files, 64 exact and four adapted active mappings at intake, plus 145 archived originals. All 20 release files matched. The four wheel probes passed. | Manual ZIP recovery is verified for 3.13.2. Automatic downloads still need an independent signed distribution. |
| PortaKit | 206 files including the full Aegis builder, 7-file runtime ZIP, legacy workflows, tests and research. The restored builder verified the original ZIP. | Complete functional adoption and confirm plugin and settings parity. |
| Local operator inputs | `engram apps list --overlay PATH/stack.toml` projects a schema-1 service, primary/light model roles and manual framework requirements without exporting endpoints or credentials. Use the same overlay for plans. | Guide only. Keep private sources, history, models and locks separate. Check Node minimum, interpreter distribution and reviewed dependencies manually. |

Before retirement review, [compare a separate Git restore with the advertised branches, tags and PR heads](DELIVERY.md#git-history-replay-on-2026-12-23). A branch and tag copy alone misses unmerged work.

The recovery indexes pin the original paths, SHA-256 values and Git blob IDs. The restorer checks full source tree IDs and refuses an existing output or damaged archive. Original workflows remain inert inside each snapshot. Use the maintained sibling packages in this checkout for development. The snapshots are historical evidence. A scratch Git bundle rehearsal restored 23 ContentFlow and 151 PortaKit refs including pull refs, with matching ref lists and clean Git integrity checks. Bundles, issues, review discussions and CI history are outside the committed public snapshot. Preserve a durable, reviewed export before considering retirement. The public source and release archives do not confer permission to publish, sign or delete.

## Traceability

The [requirements](requirements.csv), [design](DESIGN.md), [operator target](OPERATOR.md), [acceptance cases](acceptance.csv) and [cutover plan](DELIVERY.md) define the destination. The table below records narrower implementation evidence. A test function's T number groups related checks. W0–W6 retain 96 scoped PASS cases from local checks, Windows CI and artifact comparisons. W7 adds eight first-move and release checks. T100, T102 and T103 passed the selective editor and caller rehearsals. The other five remain NOT_RUN. Read both groups separately. NOT_RUN means the full scenario has no qualifying result yet, including cases with partial unit coverage. These results do not certify Windows behavior.

| Work | Implemented and exercised | Still required before the corresponding claim |
|---|---|---|
| W0 | 61 public source rows → 52 app IDs, 9 overlaps, 28 PortaKit selectors, 3 multi-variant IDs. See `test_apps_inventory.py`. | Complete deployed override comparison, adoption of old trees and full alias compatibility. |
| W1 | Deterministic dependency expansion, exact hosts, cycles, choice groups, managed Python presence, offline blockers. See `test_apps_plan.py`. | Per-consumer compatibility, persisted defaults and reverse-dependency protection across owners. |
| W2 | Numbered selector, mixed selection review, CLI JSON, stale approval and explicit export. See `test_apps_cli.py`. | Native terminal width, accessibility, per-item progress and receipt export. |
| W3 | Minimal offline launcher fixture, cache and file checks, install, update, detach, rollback, simulated interruption and moved root. See `test_apps_store.py`. | Full 7-Zip on Windows, live plugin compatibility and broader settings preservation, interrupted phases on real volumes and clean-host online setup. |
| W4 | Three standalone installer pins, offline import, status interpretation and explicit external checks against fixtures. See `test_apps_handoff.py`. | Publisher qualification, controlled UI handoff, live post-install checks and restart on Windows. |
| W5 | Standalone builds, existing Lite owner diagnostics, tool parity and offline pair probe. See `test_apps_sources.py` and `packs/contentflow/tests`. | Signed publication, single-writer adoption, native media, Office and local inference checks. |
| W6 | Old and new release paths, verified Aegis mirror, historical release inventory check. See `test_apps_bridge.py` and `packs/verify_archive.py`. | Source-independent restore drill, retained issue and branch history, tested client reinstall or upgrade path and owner approval. |
| W7 | T100 verified direct and saved selections, an approved style and plugin loading on two starts. T102–T103 exercised a real shortcut and script through update and fallback. [First-move design](DESIGN.md#first-move-requirements-and-design) and [qualification plan](DELIVERY.md#reinstall-first-transition). | Independent clean and offline setup, private recovery and per-source field evidence including deployed callers. |

### Scoped evidence on 2026-12-16

The Linux app suite passed 168 tests with two Windows skips. Including the pack acquisition and sequence tests yielded 194 passes and three skips. The standalone pack suite passed 126 tests with two skips. Fresh source checkouts matched every restored ContentFlow and PortaKit file. The public parser now includes the manual exit option. Test ZIPs use fixed timestamps so a clock tick cannot change a plugin pin. T028 covers Korean cell widths in captured output. T050 simulates changing the mounted directory after a switch. T086 rejects a copied approval, changed host and unrelated manual receipt. T058–059 use reported MSI codes and probes, T061 detaches a receipt, and T064 exercises the redirect handler. T078 uses independent registration fixtures. T083 measures the test host against verified synthetic blobs. T085 combines the Korean app move test with the existing [Windows environment relocation proof](https://github.com/greatgc-flow/Engram/actions/runs/49311444015). T087, T095 and T096 exercise operator evidence packets. At that checkpoint T056 and T057 were still open. The manual folder review added on 2026-12-17 tests changed bytes, host, expiry and cancellation separately. Its Windows test dismisses only the review dialog owned by the test thread.

### Installer evidence on 2026-12-18

[Windows CI on 32b626b](https://github.com/greatgc-flow/Engram/actions/runs/50281848074/job/155089858033) passed 3,172 tests including 184 app tests. Four tests were skipped and four warnings were reported.

- T056 uses the folder review gate with an instrumented dispatch target. Changed bytes, expiry, a different host, copied root or different operation stop dispatch. Failed checks consume the ticket. The valid control dispatches once.
- T057 opens a restricted Windows Installer session for a temporary MSI with no payload. The fixture clicks its own Cancel button. Windows Installer returns 1602. Passing that actual code to the manual result command yields CANCELLED on two subsequent reads without a retry.
- These tests do not qualify vendor packages, automatic exit-code capture, elevation or signer trust. Production review opens only the containing folder. Assisted vendor execution remains disabled.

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

### Local evidence through 2026-12-14

- 154 app tests passed on Linux with synthetic fixtures, including interrupted switches, offline subset approval, settings and plugin preservation, malformed installer metadata and profile round trips. The Windows-specific host suite is tracked separately in PR 199. The standalone suite had 126 passes and two skips for a pinned Linux FFmpeg binary and a Windows process tree.
- The original ContentFlow installer created a Korean OCR data receipt. Import, profile export, verified local cache and offline activation reproduced 1,677,415 bytes in a separate slot without changing the source files or timestamps.
- The conditional file rehearsal verified 328 WinMerge files including four bundled scripts and two Everything files. Both selections reapplied offline without changes. Runtime containment remains unverified.
- A separate offline rehearsal with the three pinned vendor ZIPs verified 215 editor files, 271 with both plugins, unchanged reapply and 215 after rollback. No DLL was loaded.
- The file rehearsal used vendor bytes downloaded outside the manager, checked against the catalog and imported into a temporary cache. Offline apply verified paths in a Korean-named directory for 7zr, Notepad++, grepWin, Miller, dasel, Pandoc, Poppler, whisper.cpp, FFmpeg, Graphviz, English and Korean trained data and the base speech model. The initial grepWin entry failed until corrected to the actual x64 filename. No target executable was launched.
- Offline installer staging verified eSpeak NG (12,765,862 bytes), Tesseract (26,573,224) and LibreOffice (376,311,808). The catalog records the WinGet manifest blob IDs. Native signer checks, online redirect behavior and desktop installation remain unqualified.
- ContentFlow source at `01bd1395c32529c1ceef7d566d4a0d65c9ebe5a3` supplied both MIT packages, validation tools and tests. Project-relative development paths were adjusted for sibling build roots. Legacy documentation-only tests and workflows remain at source. The two local Linux builds passed offline verification but differed from published wheel bytes. Never substitute those outputs for a signed release.
- All 20 original assets matched [the release inventory](../../../packs/releases.json) by size and digest. All four original release directories passed the standalone release verifier and wheel smoke. The later rehearsal above also verifies recovery from the tracked byte copies.
- PortaKit at `3597bbc21ff354253712fcf4f8d6d70754400873` supplied the tool records and Aegis. Its builder reproduced the 230,552-byte ZIP. The [Engram mirror](../../../packs/aegis/Aegis-4.1.0-ps2.zip) matched SHA-256 `26f955a833ebbb6b0e32c685deb35355c293e0b3fb0c68ffbfd8d11bbc77e2dc` on download, including six verified entries plus the checksum index. Keep mirror commit `2df999bd95ceb51be400212e7624a6b80fa861e1` reachable or repin before release.

The public starting point is Engram `1df915acb4d474470f7626ab48586b2671c8e592`. The shipped metadata and source inventory have separate roles. Historical reference hashes never authorize installation.
