# Environment resilience guide: Python, venv, folder moves, backups

Engram keeps its own Python (`_sys/env/python`) and virtualenv (`_sys/env/venv`). This guide covers what happens
when they break, when the folder is moved or renamed, and how Engram keeps (and tidies) backups of what it replaces.
Design record: [`design/engram-env-resilience-design-2026-10-02.md`](design/engram-env-resilience-design-2026-10-02.md).

## Principles

- **Detect, plan, confirm, apply, verify, commit or roll back.** New plans for `repair`, `relocate`, `tidy`, `restore`,
  `reset` and `snapshots restore` are a dry run until you pass `--apply`. `engram update` for core, runtimes and
  tools asks then executes (`--yes` skips the prompt); `--only python|venv|packages` and `--latest` preview until
  `--yes`. Recovery (`repair`/`relocate` `--resume` or `--rollback`) executes directly and rejects `--dry-run` (exit 2).
- **Move, never delete.** Anything replaced (Python tree, venv, package list) is moved into a registered backup first.
- **One commit point.** Each operation writes a journal (`_sys/data/state/env-op.journal.jsonl`). Until it reaches `COMMITTED`
  (or `ROLLED_BACK`), only `help`, `version`, `doctor`, `isolation`, `repair`, `relocate` and `snapshots` run; `snapshots restore --apply`
  is refused there too (exit 14, #112), while list/show/pin/unpin and the restore preview stay available.
- **Idempotent and resumable.** Re-running a command after a crash is safe.
- **Python swaps run from a runner copy.** The running interpreter cannot replace itself on Windows, so the engine
  copies it to `data/temp/env-op/<op>/runner`, exits with code 75, and `dispatch.bat` re-runs the same command there.
  This is automatic; the handoff path is ASCII and relative, so Korean/space-containing install roots work.

## Scenarios

| Situation | What to run |
|---|---|
| `_sys\env\python` deleted, venv kept | `engram repair`, `relocate`, `snapshots`, `doctor` and `isolation` cannot run without the managed Python (they print where to go). Run `_sys\core\bootstrap.bat` first: it keeps the venv, restores Python from the pinned download (verified against a declared hash when available, with a recorded cache hash) and re-verifies the venv. Then run `engram repair` (plan) and `engram repair --apply` if it reports drift. (An interrupted swap with a journal is different: `engram repair --resume/--rollback` runs on the alternate interpreter.) |
| venv broken or points at a missing interpreter | `engram repair --apply` (venv is quarantined as a backup, rebuilt, packages restored from the recorded list) |
| Folder moved or renamed | `engram relocate` (plan) then `engram relocate --apply`; pass `--from <old path>` if the old path cannot be detected; `--remap-ai-state` rewrites path references in AI CLI state |
| Python version change | `engram update --only python [--to X.Y.Z] [--force]` (snapshot, swap, venv refresh/rebuild, packages) |
| venv packages only | `engram update --only packages [--all-packages]` |
| Interrupted operation (journal not terminal) | `engram repair --resume` (roll forward) or `engram repair --rollback` (undo); both hand off to the runner automatically when Python is involved |
| Unsure | `engram doctor` reports drift, journal state, stale registry entries |
| Committed journal with unfinished post steps | `engram repair --resume` finishes the post steps |
| Journal has no readable phase | Follow the [damaged journal procedure](#damaged-environment-journal) |


For Python swaps, a PATCH keeps `env/venv` and its packages and refreshes
its interpreter link. A MINOR rebuilds it with `virtualenv` (embedded Python
has no stdlib `venv`), reinstalls the baseline for the new interpreter,
restores requested packages at recorded versions, and reinstalls editable
installs whose paths exist. The warning counts skipped editable installs without
printing project names or paths. After restoring each missing source folder,
open the target Engram shell and run `python -m pip install -e .` from that
project. For disconnected use, add `--no-index --find-links "D:\Engram Media\wheels"`
with the actual folder containing the build and runtime dependencies. Run
`python -m pip check` and verify the import path in a new process. Failures
before commit roll back both trees. See the Venv paragraph and package flags
in [`engram update` help](../_sys/core/help/update.txt).

Useful flags: `--apply`, `--dry-run` (no-op alias of the default for new plans; rejected with recovery flags), `--yes`/`-y` (skip prompt), `--offline` (use cached download only), `--json`, `--only`.

Exit codes are listed per command in [`cli_reference.md`](cli_reference.md#exit-codes) (`engram <command> --help`).
`75` is a hand-off to the runner interpreter, handled by `dispatch.bat`, not an error.

## Damaged environment journal

Run `engram repair --archive-journal` to see the journal timestamp, last readable records,
and the results of the Python, venv, and manifest checks. The preview also lists
pending backups, exchange work, staged paths, and remaining operation work.
Run the printed recovery steps in PowerShell in the order shown. Each move
requires a vacant destination. For exchange work without a destination map,
inspection records a permanent archive block. Restore the installation from a
full copy or set it up in a new folder.

Once all unfinished work is clear, run the printed command with `--yes` in Command Prompt.
Repair moves the journal unchanged to a dated `_sys/data/state/journal-recovery-*`
folder. Run the printed doctor command and keep the recovery folder.

If a program holds the journal open, close it and retry. If no local Python can start,
unpack the same release in a new folder, bootstrap Python there if needed, and run the
printed `repair --inspect-journal` command from that folder. The command uses the new
Python on the original installation and prints the applicable next step.

## Backups and `engram snapshots`

Every replaced item is registered under `_sys/data/backups/env/<kind>/<name>` with a `BACKUP.json` marker. Kinds include
`python`, `venv`, `venv-freeze` (package list), `venv-interp`, and `state`.

```
engram snapshots list [--json]
engram snapshots show <name>
engram snapshots pin <name>        # exempt from tidy
engram snapshots unpin <name>
engram snapshots restore <name> [--apply]   # dry run unless --apply; never overwrites
```

`engram tidy --apply` prunes backups by retention (newest kept, pinned and not-yet-committed ones never touched).
Restoring Python/venv backups is not supported yet. Keep these backups;
`engram repair` repairs the current environment and does not select a saved backup.

### Leftover `_old` folders (`engram tidy`)

Older Engram versions, and some runtime updates, leave the previous copy of a runtime next to the new one as
`_sys\env\<name>_old` (for example `python_old`, `nodejs_old`, `vscode_old`). Plain `engram tidy` never touches them.

| Goal | Command |
|---|---|
| See what would be adopted | `engram tidy --adopt-legacy` (dry run; `--deep` implies it) |
| File them as backups, delete after the normal 14 days | `engram tidy --adopt-legacy --apply` |
| Delete them all right now, no 14-day wait | `engram tidy --purge-legacy` (preview with sizes), then `engram tidy --purge-legacy --apply` (asks `[y/N]`; `--yes` skips) |
| Keep one forever | `engram snapshots pin <name>` before purging |

`--purge-legacy` adopts valid `_old` folders and then deletes **every** `legacy-old` backup. It never deletes pinned
entries or any other backup kind, takes the environment lock while it works, and refuses (printing why) while an
interrupted-operation journal exists (exit 14), while another operation holds the lock (exit 11), or when the running
Python interpreter lives inside something it would delete (exit 11). Declining the prompt exits 3.

The full command reference is [`cli_reference.md`](cli_reference.md); every command also has `engram <command> --help`.

## Known limitations

- Core-update's PowerShell helper still stages its backup under `data/temp/core-update`; the next layout migration run registers it (a later release may write straight into the registry).
- A root-move hint is only cleared once `engram relocate` / `engram repair` completes.

## Python version updates

Close processes using the target Python or venv before applying an update. If
preflight reports a PID, identify and close the application normally before
retrying. A clean rollback means the requested update failed. Run
`engram doctor` to confirm the retained version before another attempt.

The development build restores a missing or empty
`_sys/data/setup-files/get-pip.py` from PyPA when online and checks the
download against the reviewed SHA-256 before caching it. A Python update
also verifies a nonempty local copy before running it. If the digest differs,
the updater preserves the local file and uses a verified temporary download
when online. Offline updates stop before swapping Python. Save any custom
copy separately and supply the reviewed script and required packages before
retrying offline. If PyPA changes the download, review the new
release before refreshing the pin. A staged Python must import pip and
virtualenv before a venv refresh or rebuild can replace the live interpreter.
For 3.13.2, restore the missing file from [PyPA](https://bootstrap.pypa.io/get-pip.py)
before retrying `engram update --only python --yes`. Keep backups until verification.

### Prepare local wheels for an offline Python update

This procedure applies to the development build after 3.13.2.

On a connected Windows machine with the target Python version and architecture,
use a clean directory and a trusted package source. For example, to collect the
bootstrap wheels with the target interpreter in your shell, run

```bat
python -m pip download --only-binary=:all: --dest "D:\Engram Media\wheels" pip virtualenv
```

Also collect the required baseline packages, snapshot versions, dependencies
and build requirements for editable projects. Keep their source folders
available. Verify the files before copying them into
`_sys\data\cache\wheelhouse` on the destination. Use a separate set per
target and avoid mixing unreviewed wheels with your selection.

If preflight reports `offline build dependencies unavailable`, check
`[build-system].requires` in each project's `pyproject.toml`. Collect those
versions and their dependencies on the connected machine. Verify and copy
the wheels, then retry the same command. A backend installed in the old
venv cannot supply an isolated build. Keep build isolation enabled.

`engram update --only python --offline --yes` uses the declared pin by default.
It still requires the verified interpreter archive and reviewed get-pip.py
in `_sys\data\setup-files`. With the wheel directory present, pip receives
`--no-index` and the local folder during bootstrap, virtualenv installation,
restore preflight and package restoration. Online updates ignore this directory.
Remove remote find-links settings from the shell and pip configuration before
a disconnected run. Offline mode does not isolate network access by third-party
build scripts. Existing minor-version readiness checks still apply.

Patch vs minor selection, `--latest`/`--to`, the minor-jump readiness check and the unpinned-hash warning are
documented once, in the `engram update` section of [`cli_reference.md`](cli_reference.md#engram-update).
