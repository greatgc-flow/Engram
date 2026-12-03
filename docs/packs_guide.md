# Optional app packs

An optional app pack adds a command and has its own installation and data folder. Engram v3.13.1 ships signed catalog sequence 3 with these approved releases. Engram verifies each ZIP against the signed catalog.

| Pack name | What it adds | Try it after installing |
| --- | --- | --- |
| `contentflow` (Lite 0.2.1) | Local PDF OCR, transcription, narration and workflow previews | `contentflow brief preview` |
| `ai` (Lite 0.1.0) | Local Ollama text generation and provider checks | `engram-ai --help` |

For standalone setup, media tools, models and first commands, see [Install and use ContentFlow](https://github.com/greatgc-flow/ContentFlow/blob/main/docs/INSTALL.md).

Engram does not install or update MarkItDown GC, PeerHub, faster-whisper and
similar pip packages. Use the [manual pip tool commands](#manage-pip-tools-yourself). Hindsight, its Python dependencies and PostgreSQL/pgvector
are also user-installed, with guidance only. The AI pack can check a separately
prepared Hindsight environment. [AI pack setup](https://github.com/greatgc-flow/ContentFlow/blob/main/packs/ai/README.md)

## List and install

Open an Engram terminal. `engram pack list` shows each approved version and its install status. If the ZIP is missing locally, Engram downloads it from the URL in the signed catalog after you approve the install. `--dry-run` previews without writes or downloads. It shows the download URL and size and identifies the selected managed Python or verified cached Python archive.

```powershell
engram pack list
engram pack install contentflow --dry-run
engram pack install contentflow
contentflow brief preview
```

For Local AI, use `engram pack install ai`, then run `engram-ai --help`. Add `--yes` to skip the confirmation prompt.

For offline setup, get the ZIP for the version listed by Engram and verify it. Run `engram pack install contentflow --from .\contentflow-X.Y.Z.zip` or `engram pack install ai --from .\ai-X.Y.Z.zip`. Use `--from` also when the catalog has no download URL for the release. [Pack downloads](https://github.com/greatgc-flow/ContentFlow/releases) · [Checksum steps](https://github.com/greatgc-flow/ContentFlow/blob/main/docs/INSTALL.md#download-and-verify)

ContentFlow needs managed CPython 3.12. Local AI accepts 3.12, 3.13 or 3.14. If a compatible version is missing, run `engram python install 3.12` while online. For an offline install, put the exact Python archive requested by Engram in `<Engram root>\_sys\data\setup-files\python-archives`.

Python auto-provisioning commits separately, so the runtime remains available for reuse if the pack install rolls back.

## Run a pack

Use `contentflow` or `engram-ai` directly in an Engram terminal. In another PowerShell window, use the full path to the command. Replace `C:\Engram` with the folder containing `engram.cmd`.

```powershell
& 'C:\Engram\bin\contentflow.cmd' --help
& 'C:\Engram\bin\engram-ai.cmd' --help
```

## Update a pack

New approved pack versions come with Engram core releases. Update Engram first, reopen its terminal, then list the packs and check the approved version.

```powershell
engram update --without-pack
engram pack list
```

Run `engram update --check` to preview compatible patch updates. For a patch with a download URL and no verified local archive, Engram reports “archive will be downloaded on confirm.” Close the app, then run `engram update` and approve the update.

To update from a local pack ZIP, including for a release without a download URL, verify the new ZIP and put it in the pack cache. Set `$packZip` to your ZIP and `$packCache` to the folder under your Engram installation. Engram looks up the archive by its SHA-256 filename.

```powershell
$packZip = 'C:\Downloads\contentflow-X.Y.Z.zip'
$packCache = 'C:\Engram\_sys\data\packages\artifacts'
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $packZip -ErrorAction Stop).Hash.ToLowerInvariant()
New-Item -ItemType Directory -Force -Path $packCache | Out-Null
Copy-Item -LiteralPath $packZip -Destination (Join-Path $packCache "$hash.zip")
engram update --offline
```

`--offline` skips pack downloads. Engram can still check core and tools online. Close the app before approving the update. If Engram cannot find the ZIP, check the listed version, the cache path and the filename.

### Migrate ContentFlow from 0.1.0 to 0.2.x

An installed 0.2.0 updates to 0.2.1 as a normal patch. Only 0.1.0 needs these steps.

`engram update --check` and `engram pack install contentflow` report `MIGRATION_REQUIRED` for this upgrade. Download the candidate ZIP from the displayed signed catalog URL to a location you choose. The message gives its expected size and SHA-256. Keep that ZIP for the reinstall.

1. While 0.1.0 is still installed, run `engram pack install contentflow --verify-only --from PATH`. Replace `PATH` with the downloaded ZIP path. This checks the ZIP against the signed catalog and validates its Lite archive structure without acquiring the pack or provisioning Python.
2. After verification succeeds, close ContentFlow and run `engram pack remove contentflow`. Removal keeps workspace data in place.
3. Run `engram pack install contentflow --from PATH` with the same ZIP. Install verifies the archive it stages and reuses the retained data.

## Remove a pack and keep its data

In an Engram version with `pack remove`, close the pack and its running processes first. Preview the removal, then approve it. Use `ai` in place of `contentflow` to remove Local AI.

```powershell
engram pack remove contentflow --dry-run
engram pack remove contentflow
engram pack list
```

Engram removes the launcher and keeps pack data under `<Engram root>\_sys\ContentFlow` or `<Engram root>\_sys\AI`. Workspaces and settings stored there stay in place for reinstall. Files you saved elsewhere and separately managed Ollama models stay where you put them. Removal moves program generations and venvs to `app\quarantine\<operation ID>` under the pack folder, so it may leave disk space in use.

If ContentFlow 0.2.x fails to install after `engram pack remove contentflow` succeeds, the CLI cannot restore 0.1.0. The 0.1.0 programs stay in quarantine and your data stays in the pack folder. Fix the reported error, then retry `engram pack install contentflow --from PATH` with the verified 0.2.x ZIP.

## Recover an interrupted install

Run `engram repair --resume` and check the result with `engram pack list`. An interrupted pack install rolls back to its state before that install. If the pack is absent or only its data remains, retry the install. If Engram reports that recovery is still required, use `engram repair --help` for the available recovery options.

## Manage pip tools yourself

Keep each pip tool in its own virtual environment in a folder you choose. Engram updates never change these environments. The commands use Engram's managed Python 3.12. If `engram python list` does not show 3.12, run `engram python install 3.12` once. Name each subfolder after its pip package, so one command can update all of them.

Run these lines in an Engram PowerShell terminal to install one tool. Replace `markitdown-gc` with `peerhub`, `faster-whisper` or another package name.

```powershell
$tools = "$HOME\pip-tools"
$name = 'markitdown-gc'
engram python run 3.12 -- -m venv "$tools\$name"
& "$tools\$name\Scripts\python.exe" -m pip install $name
```

Define `$tools` and `$name` again in each new terminal before running these commands.

| Task | Command |
| --- | --- |
| Update one tool | `& "$tools\$name\Scripts\python.exe" -m pip install -U $name` |
| Update every tool | `Get-ChildItem $tools -Directory \| ForEach-Object { & "$($_.FullName)\Scripts\python.exe" -m pip install -U $_.Name }` |
| List available updates | `& "$tools\$name\Scripts\python.exe" -m pip list --outdated` |
| Check dependencies | `& "$tools\$name\Scripts\python.exe" -m pip check` |
| Pin a version | `& "$tools\$name\Scripts\python.exe" -m pip install "$name==VERSION"`, replacing `VERSION` |
| Run its command | `& "$tools\$name\Scripts\markitdown-gc.exe" --version`, or add `$tools\$name\Scripts` to `PATH` for the session |
| Remove | `Remove-Item -Recurse "$tools\$name"` |

`pip install -U` updates the named tool and installs any dependency it newly requires. It upgrades other dependencies only when the new version needs them. If an update breaks a tool, pin the previous version. faster-whisper is a Python library with no command. Use its environment's `python.exe` for scripts that import it.
