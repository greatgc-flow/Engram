# Handoff: App Manager and in-place update (PR 199)

State of 2027-01-01, 21:00 KST. A new session can go on from a clone of this repository with this page.
Update this page in the same change whenever the state below changes.

## Start here

1. `git fetch && git switch feat/app-manager-20261213`. Draft PR 199 merges this branch into `main`.
2. Read this page, then [docs/design/app-manager/README.md](docs/design/app-manager/README.md) and [plan/slices.md](docs/design/app-manager/plan/slices.md). `DESIGN.md`, `DELIVERY.md` and `acceptance.csv` beside the README hold the design, the evidence and the acceptance cases.
3. Release recipe and pitfalls: [docs/maintainer_handoff.md](docs/maintainer_handoff.md). Gates: [docs/release_gate.md](docs/release_gate.md).
4. Take the first open item of [Next steps](#next-steps).

## Goal

- Engram finds and manages everything installed in an Engram folder: portable tools, pip packages and npm packages, with install, update, repair and a way back.
- Tools used by several projects are updated by Engram on a command, after an in-use check, with the old version kept and project pins respected.
- An installation of the released 3.13.2 can be updated in place to 3.13.3, and work goes on without a new setup.
- Nothing of this has been applied to a live installation.

## Branches

| Branch | Content | State |
| --- | --- | --- |
| `feat/app-manager-20261213` | everything finished | code checked at `ee69e7f2` by hosted gate run 53129726997: all jobs green; later commits are documents only |
| `wip/pip-file-repair` | slice 3, `engram apps environment preview main --repair` | NOT reviewed after its correction; do not merge yet |
| `wip/component-coverage` | older attempt at all components in one change | stopped, never passed review; a source of ideas only, do not merge |

The local branches `gate-record`, `npm-view`, `tool-pins`, `component-inventory` and `wp2-env-overrides` hold nothing that is missing here.

## Finished on the branch

Newest first. The commit messages hold the details.

| Commit | Result |
| --- | --- |
| `ee69e7f2` | Optional `_sys/data/state/tool-consumers.json` protects pinned tools on install and update; `--exact` is the explicit way through. Last review 83, its two points then closed with tests and not reviewed again |
| `36909b26` | `engram apps environment preview npm`: read-only view of the global npm prefix. Review 88 with one High, accepted as a known gap (below) |
| `8ef00ed4` | pip packages of the main environment through preview and approved `engram apps apply`. Review 94 |
| `0367d9bb`, `8877b5fb` | the upgrade gate no longer opens the helper's journal while it is written, and reports more when it stops |
| `16cc60f1` | recovery of interrupted file exchanges (slice 1) |
| earlier | takeover, update and undo for pip environments; read-only `engram apps check`; local settings in an override file that survives an update |

Acceptance: 99 of 104 cases, 95.19. T097, T098, T099, T101 and T104 are NOT_RUN. Never change the denominator or write PASS without a run.

## Decisions and why

- **Eight small slices instead of one change.** The single large change failed review again and again. Each slice has its own entry point, tests and review.
- **npm: copy the whole global prefix, change the copy, check it, swap two folders, keep the old one.** npm changes neighbours and launchers in ways that a per-file plan cannot foresee ([plan/choice.md](docs/design/app-manager/plan/choice.md)). Launcher files are not opened; hard links and streams belong to the copy slice.
- **Pins may refuse more than necessary, never less.** A Node swap needs the whole shipped list of kept paths; a folder that is not empty counts as installed; an automatic start keeps the installed version. The remaining gaps are listed in the operator guide and accepted.
- **One writer lock**, also held while `engram update` or `engram repair` waits for an answer. A second command stops with exit code 11.
- **An interrupted 3.13.2 update is told, not judged.** The 3.13.2 helper can die while writing its journal when another program has it open. "New and whole" files with a journal left at `IN_PROGRESS` then block every later core update. Code that tried to prove such an installation whole was rejected with 56 points: proof needs the original release and a stopped helper ([findings](docs/design/app-manager/plan/interrupted-update-findings.md), [review](docs/design/app-manager/plan/interrupted-update-review.md)).
- **Not built:** undo of a Python update after its commit; automatic repetition of a red gate without evidence of a passing fault.
- **Way back after a live update:** a full copy of the installation folder made before it.
- **Marks:** 81 with no open High finding; 91 for code that deletes, replaces or saves data and for releases. Under about 50 changed lines no scored review.

## Next steps

1. **Slice 3, pip file repair** (`wip/pip-file-repair`, based on `8ef00ed4`). The three findings of [the review](docs/design/app-manager/plan/pip-file-repair-review.md) (72) are corrected: a path claimed by two packages is refused, only files owned before are removed, the preview lists everything that apply does. Its focused tests passed. The full sweep was not finished: 682 tests of part 1 of 6 passed with one error in `test_isolation_check.py`, and a worker stopped in `test_no_double_colon_comment_hazard_inside_paren_blocks`; find out whether these are faults of the test host. Then review (mark 91), rebase onto the branch, test, merge, push, gate.
2. **Notice for an interrupted update.** `engram update` looks for an unfinished old journal without inventory before the handover, writes nothing, exits not 0 and names a section of `OPERATOR.md`. That section gives tested steps: restart Windows, compare the program files with the release archive, move the named journal folder away and keep it, update again; if the files differ, restore the copy. Cases that settle by themselves today (table in the findings) stay so, with a test each. Aim: under 50 lines outside tests. Needed before PR 199 merges.
3. **Lost error text in the gate.** Run 53126474666 stopped while the released 3.13.2 set itself up (`provision.deploy`, component `git`), before the candidate was used; the log cuts the reason. Keep that text in the HOLD message of `tools/release_gate/upgrade_harness.py`. The same commit passed in the next run; the cause is unknown.
4. **Conflict with `main`.** `167d18cb` (#201, Claude, Codex and agy are updated by hand only) conflicts with this branch in `CHANGELOG.md` and `_sys/core/provisioner.py`. Resolve it with the intent of #201 kept, and check it against the pins in `provisioner.py`.
5. **Rest of slice 4 and slices 5 to 8** ([plan/slices.md](docs/design/app-manager/plan/slices.md)): launch guard, check of a retained npm copy, preview of an npm import, apply and restore of the npm prefix, rebuild of the pip environment for a Python patch. Designs: [pip](docs/design/app-manager/plan/design-main-v8.md), [npm](docs/design/app-manager/plan/design-npm-v4.md).
6. **Shared tools** ([plan/design-tools.md](docs/design/app-manager/plan/design-tools.md), [plan/install-reliability.md](docs/design/app-manager/plan/install-reliability.md)): more in-use checks, binding of the approval, install reliability, `uv tool` and `winget`, undo for provisioned tools.
7. **Rehearse the released 3.13.2 to 3.13.3 core-only update** on a separate installation before any takeover of packages.
8. Then ask the owner about the merge of PR 199, signing, release and the first live update. Each needs its own approval.

## Open decisions of the owner

Needed only before a live update. The recommendation is in brackets.

1. May the settings file `_sys/env.json` of the live installation be read? [yes]
2. Order of the installations, with all sessions closed? [the least used first, the development installation last]
3. Full copy of each installation before its update? [yes]
4. Does the owner use the client for five minutes after the first update? [yes]
5. Which installation is the first for the takeover of pip packages? [the first one updated]
6. Block npm install scripts and private registries by default? [yes]
7. Keep the previous version and adopted originals until their deletion is approved? [yes]

## Known gaps

- npm view: of two commands with the same name in a `directories.bin` tree whose folders differ only by letter case, it can name the wrong one; a command named `__proto__` is shown although npm drops it.
- Retry commands for cmd do not work when the installation path contains a literal `%NAME%`.
- After a move of the portable root, `source_path` is stale. After a partial refresh launchers are not generated again.
- A read-only shipped file makes the update roll back. A 3.13.2 backup folder for the same target makes the new helper refuse.
- Without its receipt, a clean-up of leftovers treats every generation as unreferenced.
- `check_tool_updates.py`: a relative batch handoff can fail with WinError 2; the standalone wrapper writes declarations before the bootstrap; `updater` check and dry-run write proposals outside the writer lock.
- The clean room asks GitHub's API without a token and can meet its rate limit.
- pyright reports errors on the whole package; there is no baseline.

Not run: pyright and network tests on the newest commits, physical FAT32 and exFAT, power loss, long paths, a second Python version, start time with 100 packages, a live look-up of new versions by `apps check`, normal client use after an update, any live update.

## How to work here

- Tests, from the repository root, with an empty folder as `PEERHUB_CONFIG_HOME` and `PEERHUB_DB` unset:
  `python -m pytest -q -n 2 -m "not network" -p no:cacheprovider --basetemp=<short folder outside the repository>`.
  Run the affected modules first; always add `test_boundary_imports`, `test_budget_single_authority`, `test_check_unreferenced_functions`, `test_doc_consistency`, `test_fresh_install_defects`, `test_cli_help_contract` and `l1_core/test_contracts`.
- Known faults of a test host, not of the code: `rpds` missing on Python 3.14; loopback refused (WinError 10013) in `test_local_media_watch`; line wrapping of two output cases.
- Hosted gate: `gh workflow run sandbox-gate.yml --ref feat/app-manager-20261213`, 20 to 40 minutes. `clean-room-sandbox` is normally skipped. Start a new run instead of repeating failed jobs. It must be green on the last code commit before a merge.
- Run one heavy job at a time on a desktop PC; four side by side used up the memory.

## Limits

- No merge to `main`, signing, release, archiving or live update without the owner's explicit approval. No force push.
- Never overwrite a live Engram folder, its settings or databases, and start no program inside one for a check.
- This repository is public: no private names, host paths, settings values, credentials or readings of a real PC. Use invented examples.
- The list of tools found on the owner's PC and the recovery copies are private and stay outside this repository. The work above does not need them.
