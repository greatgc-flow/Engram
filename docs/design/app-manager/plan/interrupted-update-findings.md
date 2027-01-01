# Upgrade gate journal observation

`tools/release_gate/upgrade_harness.py:264` adds 11 lines. The harness polls modification time and size every 0.1 s and reads each stable snapshot once after 2 s. The launch paths, 3 s and 120 s limits, terminal states and diagnostics are unchanged. Test diff is +67/−12.
Windows metadata probe on the two archive helpers reached `COMPLETED` with exit 0 while sampling the pointer 14 times for 3.13.2 and 45 times for 3.13.3 across terminal publication. The 3.13.3 helper matched the branch byte for byte.
`test_public_update_reads_each_stable_journal_once` failed on HEAD with 61 opens and passed with two, at 3 s and 8 s. It covers size-only and timestamp-only changes. Standalone `upgrade_harness.py seed` and `run` passed upgrade and injected rollback using the previous updater.
Gate audit found one other read during helper execution. The fault wrapper reads its journal synchronously between the helper's writes. Handoff inventory excludes update scratch and runs before parent exit. The prior lane's disposable repeat script also reads live journals on timeout.

### Released 3.13.2 helper

Runs used the archive's `engram.cmd`, a separate Python 3.14 runtime and the local 3.13.3 archive. Each lock restricted writes for 1 s. Installation states compare file hashes across both payloads.
The initial updater exited 0 saying “Engram will finish updating to 3.13.3 after this updater process exits.” In each row the detached helper exited 1 with a `Set-Content` sharing error. Follow-up commands ran with the code left in place.

| Blocked write | Installed files and journal | Next `engram update --only core` (confirmed) | Next `engram repair` |
| --- | --- | --- | --- |
| First `IN_PROGRESS` (pre-existing empty journal) | Old and whole, empty journal | Handoff, then `COMPLETED` | Dry-run plan |
| Second `IN_PROGRESS` | Old and whole, `IN_PROGRESS` | Handoff, then `COMPLETED` | Dry-run plan |
| `ROLLBACK_IN_PROGRESS`, after full copy | New and whole, `IN_PROGRESS` | Handoff, then helper refusal below | Dry-run plan |
| `ROLLBACK_IN_PROGRESS`, after launcher-only copy | Mixed, `IN_PROGRESS` | Handoff, then `COMPLETED` | Dry-run plan |
| Final `COMPLETED` | New and whole, `IN_PROGRESS` | Handoff, then helper refusal below | Dry-run plan |
| Final `FAILED_ROLLED_BACK` | Old and whole, `ROLLBACK_IN_PROGRESS` | Handoff, then `COMPLETED` | Dry-run plan |
| Final `FAILED_ROLLBACK_FAILED` (restore omitted one file) | Mixed, `ROLLBACK_IN_PROGRESS` | Handoff, then `COMPLETED` | Dry-run plan |

The first-write sharing error required an existing file to hold open. A successful retry repeated the original handoff message. Refusals left `IN_PROGRESS` and the new files in place. The detached helper said “Unfinished update has no usable inventory. Its backups were left in place.” The updater still exited 0.
Plain `repair` exited 0 and left the journal and payload as found. It said “Adopt existing tree into new manifest” and “Run with --apply to execute.” Fixtures with the old core also listed “Repair venv (fix findings)”.
On the branch, `update --only core` reconciled stale `REPLACING` to `COMPLETED` and said “Everything is up to date.” From stale `PREPARING` with a `FAILED_ROLLED_BACK` attempt, it completed a new update. Plain `repair` left both pointers stale. The branch replay used candidate code with its installed version set back to 3.13.2.
Gate pytest modules `test_upgrade_gate_offline.py`, `test_upgrade_harness_env.py`, `test_release_gate_b1.py` and `test_core_update_helper.py` passed with 169 passed, 54 subtests passed and 2 skips for missing embeddable Python.
The seven source-wide modules from `common-s.md` passed (361 tests, two existing warnings). The `test_updater.py -k core_staging_renamed_sys_dir` run passed (8 tests), including `end-update` and `end-preparing` for branch pointer recovery. The combined journal and pointer selection passed outside the worktree (18 tests).
Offline unit suite, six sorted round-robin parts under Python 3.14 with `-n 2 -m "not network" -p no:cacheprovider`. Part 1 exited 1 with 681 passed, 19 subtests passed, 1 skipped and the known `rpds.rpds` import error. `test_isolation_check.py` and `test_apps_plan.py::test_contract` passed on isolated Python 3.15.3 (52 tests). Part 2 exited 1 with 559 passed, 54 subtests passed, 3 skipped, 1 xfailed and 13 failed. The loopback bind was denied (WinError 10013). The 12 tidy failures came from my worktree basetemp. All 15 tidy tests passed with the disposable basetemp outside the worktree.
Part 3 exited 1 with 582 passed, 39 subtests passed, 6 skipped, 2 failed and 12 errors. All 14 tidy cases passed with the disposable basetemp outside the worktree. Part 4 exited 1 with 628 passed, 26 subtests passed, 8 skipped and 1 failed `test_apps_plan.py::test_contract` from the Python 3.14 `rpds.rpds` import error. Part 5 exited 0 with 918 passed, 30 subtests passed and 1 skipped. Part 6 exited 1 with 537 passed, 5 subtests passed, 1 skipped and 5 tidy failures. All 16 backup tidy tests passed outside the worktree.
NOT RUN — hosted gate, network-marked tests and Pyright (no grant). `tools.ci_local`, `test_skip_ratchet.py` and `test_now_md.py` were absent. `git diff --check` passed. Git status succeeded despite denied global-ignore access. The sandbox blocked combined cleanup and recursive `-Force`. Literal cleanup succeeded after clearing seven read-only test objects. Only this report remains.
