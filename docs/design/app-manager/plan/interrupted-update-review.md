VERDICT: fail
SCORE: 56/100

Reviewed uncommitted changes against `0367d9bb`. Four High findings (−9 each) and two Medium findings (−4 each). The gate requires 91 and no open High.

## Findings

1. **High — An edited manifest can certify missing shipped files.** `_sys/core/core_update_helper.ps1:291–309`. In real archive fixtures, deleting `_sys/core/updater.py` and its manifest entry yielded `COMPLETED` when the staged manifest had the same edit, and `FAILED_ROLLED_BACK` when the backup manifest had the same edit. With an empty first journal and no backup, the edited installed list alone also passed. Verify against an independently authenticated, complete inventory for the exact release, including the manifest itself. Refuse if that evidence is unavailable.
2. **High — A running released helper can undo a certified result.** `_sys/core/core_update_helper.ps1:377–390`. I paused the released 3.13.2 helper at its final journal write. Recovery returned 0 and saved `COMPLETED` while the helper was still running. Releasing it with an injected write failure rolled the tree back to 3.13.2 and left contradictory records. The released helper never opens the new lock. Require proof that the legacy helper has exited and exclude other writers through publication. Offer the offline fallback if quiescence cannot be established.
3. **High — A failed rollback can leave a candidate-only core file.** `_sys/core/core_update_helper.ps1:303–311`. A whole 3.13.2 tree plus a 3.13.3-only core Python module listed in the legacy journal’s `created_files` was certified as rolled back. Check for candidate-owned paths absent from the old inventory using the verified inventories and legacy creation record. Refuse while they remain and preserve unrelated user files.
4. **High — The printed retry can repeat a permanent failure.** `_sys/core/layout_migration.py:275–284`. With the unmodified 3.13.3 archive installed, the new preflight invokes its old helper, which exits 1 because `PlanPath` is empty. Two preflight runs printed the same close-and-retry instruction with no helper running. Running the fixed helper from outside the installation settled the same whole archive fixture. Supply a supported path to that helper for already-affected releases and reserve close-and-retry for actual contention.
5. **Medium — The journal’s plan does not bind the proof to its attempt.** `_sys/core/core_update_helper.ps1:288–293,319–337`. A plan targeting 3.13.4 under the 3.13.3 directory was marked `COMPLETED` from the 3.13.3 payload. Parse the legacy plan and verify its source version, destination version, installation root, journal path, and staging path before using its evidence.
6. **Medium — Two journals can leave a partial settlement on refusal.** `_sys/core/core_update_helper.ps1:337–343,384–385`. With a valid 3.13.3 record and an unverifiable 3.13.4 record, recovery modified the first journal and published its sidecar before returning 2 on the second. Installed files and backups stayed intact. Validate all relevant journals under the guard before publishing any terminal record.

## Verification

- `python -m pytest -n 1 -m "not network" -p no:cacheprovider` on `test_core_update_helper.py` and `test_updater.py` exited 0, 108 passed. Disposable review probes using the same runner exited 0 with 19 passed, followed by 4 real-archive false-terminal reproductions. These assertions captured the observed failures as well as the safe cases; the original probe run had two incorrect stderr assertions, corrected before the 19-pass rerun.
- With original inventories, one stale, missing, or user-edited listed file and an old or independently edited live manifest each left the journal, payload, and backup byte-identical. A user-only extra file was preserved. On a mixed archive fixture, the printed fresh-folder step produced a tree matching all archive manifest hashes and preserved the old tree. On the whole fixture, subsequent maintenance archived the backup byte for byte.
- Blocking the second journal publication left the terminal sidecar and old pointer. After releasing the handle, a retry published the terminal pointer and kept the backup byte-identical. An existing held update lock blocked recovery. A clean detached update without a legacy journal matched HEAD byte for byte across output, payload, backup, and journals.
- `git diff --check` exited 0 and `git status --short` confirmed the intended five tracked files. Git could not read the global ignore file. A broad search hit access-denied directories; all named inputs were read directly. Disposable fixtures were removed.

## Backlog

- No out-of-slice findings recorded.

## NOT CHECKED

- Full suite, Pyright, hosted or network release, end-to-end public CLI byte comparison, or process termination during settlement. Archive cases used local payloads and the fixed helper; the running-helper probe used the released helper with a disposable payload.
