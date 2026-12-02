# Optional app packs

An app pack adds a command to Engram and has its own installation and data folder. Install either pack or both. Engram checks each ZIP against the approved versions shipped with Engram.

| Pack name | What it adds | Try it after installing |
| --- | --- | --- |
| `contentflow` | Local PDF OCR, transcription, narration and workflow previews | `contentflow brief preview` |
| `ai` | Local Ollama text generation and provider checks | `engram-ai --help` |

For standalone setup, media tools, models and first commands, see [Install and use ContentFlow](https://github.com/greatgc-flow/ContentFlow/blob/main/docs/INSTALL.md).

## List and install

Open an Engram terminal. `engram pack list` shows each approved version and its install status. If the ZIP is missing locally, Engram downloads it from the URL in the signed catalog after you approve the install. The preview shows the URL and expected size for a download.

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

For an offline pack update or a release without a download URL, verify the new ZIP and put it in the pack cache. Set `$packZip` to your ZIP and `$packCache` to the folder under your Engram installation. Engram looks up the archive by its SHA-256 filename.

```powershell
$packZip = 'C:\Downloads\contentflow-X.Y.Z.zip'
$packCache = 'C:\Engram\_sys\data\packages\artifacts'
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $packZip -ErrorAction Stop).Hash.ToLowerInvariant()
New-Item -ItemType Directory -Force -Path $packCache | Out-Null
Copy-Item -LiteralPath $packZip -Destination (Join-Path $packCache "$hash.zip")
engram update
```

Close the app before approving the update. If Engram cannot find the ZIP, check the listed version, the cache path and the filename.

## Remove a pack and keep its data

In an Engram version with `pack remove`, close the pack and its running processes first. Preview the removal, then approve it. Use `ai` in place of `contentflow` to remove Local AI.

```powershell
engram pack remove contentflow --dry-run
engram pack remove contentflow
engram pack list
```

Engram removes the launcher and keeps pack data under `<Engram root>\_sys\ContentFlow` or `<Engram root>\_sys\AI`. Workspaces and settings stored there stay in place for reinstall. Files you saved elsewhere and separately managed Ollama models stay where you put them. Removal keeps a copy of the app files for recovery, so it may leave disk space in use.

## Recover an interrupted install

Run `engram repair --resume` and check the result with `engram pack list`. An unfinished first install rolls back. If the pack is absent, retry the install. If Engram reports that recovery is still required, use `engram repair --help` for the available recovery options.
