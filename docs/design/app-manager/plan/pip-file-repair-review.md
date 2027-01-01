VERDICT: fail
SCORE: 72/100

## Findings

- High (−15), `_sys/core/main_venv.py:894`, `:990`. After takeover, installing a local wheel by hand can place a user package's file at an already recorded path. In the Windows fixture, pip installed a second distribution that claimed `known.py` in its RECORD. Repair called the file damaged, then the printed apply command overwrote it and left the second distribution's RECORD pointing to the overwritten bytes. Check competing live ownership claims at preview and apply. Refuse the collision by path and name both packages. Continue using the saved record to repair a missing RECORD with no conflicting claim.
- Medium (−8), `_sys/core/main_venv.py:910`, `:978`. Reinstall from a same-version wheel that adds a module can delete pre-existing source-less bytecode for that module. The Windows fixture listed the same cache in both “Keep user or unknown paths” and “Exchange paths,” then the printed apply command deleted it. Limit invalidation to caches of sources already owned before the operation, and derive the preservation and removal messages from the same approved path classification.
- Medium (−5), `_sys/core/main_venv.py:952`, `:1027`, `:1034`, `_sys/core/apps_environment_cli.py:166`. A same-version wheel without the original entry point produced “Removed: none” and listed the launcher under “Exchange paths.” The printed apply command removed the launcher and binding. Show added, restored, replaced and removed paths and entry points explicitly in the preview and evidence. Suppress the generic package change summary for repair and reinstall when it contributes no information.

## Checked

- Windows offline Python 3.15.3, `python -B -m pytest -n 1 -m 'not network' -p no:cacheprovider` with an empty config and unset DB. The focused repair, four standalone refusal cases and declaration reconcile returned 0 with 6 passed. Real-process exchange recovery and adopted maintenance refusal returned 0 with 7 passed.
- `python -B probe.py` returned 0 using synthetic records and the real repair/apply/exchange code. Combined missing RECORD with damaged source and launcher, restored their hashes, invalidated an affected cache, and preserved neighbouring files, source-less bytecode and record bytes. Changed damage, a newly occupied path, changed neighbour and missing or corrupt retained bytes each blocked previously approved apply. A user directory at an owned path blocked preview with no live writes.
- The same probe interrupted preparation, journal opening, exchange start, all five renames, verification and both sides of commit. Public rollback restored the damaged before-image before commit. Recovery preserved the approved image after commit.
- `python -B real.py` fixture continuation returned 0. Ran the printed apply and retained-wheel reinstall arguments through the CLI. The supplied-wheel template required replacing `REVIEWED_WHEEL.whl` with the reviewed file and then applied. A plain user file where the supplied wheel wanted to add a module blocked preview and was preserved. A missing Main interpreter blocked preview. The real wheel tests reproduced all three findings above.
- `git diff --check` and `git status --short` returned 0. The tracked status matched the six files under review. Git could not read its global ignore file. The sandbox rejected removal of the disposable review fixtures, which remain in the ask's scratch directory.

## Backlog

- No deduction for the inherited approval formatter or recovery wrapper. The review exercised the printed command arguments through the public CLI entry points.

## NOT CHECKED

- Full suite, Pyright, pre-PR checks, live launcher wrapper, released updater rehearsal and network operations.
