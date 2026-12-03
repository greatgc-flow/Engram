# Release pipeline speed: design

Status: DESIGN, revised after review (2026-12-03). Owner request: cut the time from "development done" to "release published" by using asynchronous and parallel work wherever it is safe, and record a detailed, MECE guide that covers edge cases.

## 1. Goal and acceptance

| Path | Baseline (v3.13.2) | Target |
|---|---|---|
| Release PR opened to release published | 32 min | <= 13 min |
| Feature PR opened to release published (excluding human review) | 57 min | <= 13 min |
| Docs-only push to `main` | 12 min of Windows CI | no CI run |

Acceptance: the next release (v3.13.3 or later) records these timestamps in its receipt in `RESUME_HISTORY.md`. Every existing gate still runs: tests, release contracts without skips, CP949 strict gate, build, hosted clean room, upgrade, WinGet smoke, promotion checks and attestation. The weekly scheduled gate still runs the full suite.

## 2. Baseline measurement (v3.13.2, 2026-12-03 UTC)

| Time | Event | Elapsed |
|---|---|---|
| 09:38 | Feature PR #196 opened | 0 |
| 09:38-09:51 | PR CI (`test`, single Windows job) | 13 min |
| 10:00 | #196 merged; `main` push CI starts (same content again) | 22 min |
| 10:02-10:15 | Release PR #197 CI (second full cycle) | 13 min |
| 10:18:42 | #197 merged (3.7 min idle: watcher polled every 300 s) | |
| 10:18:58 | Tag pushed; gate calls `ci.yml` again (third full cycle on the same tree) | |
| 10:19-10:32 | Gate `ci / test` | 13 min |
| 10:32-10:34:38 | build-candidate, then 3 parallel gates, then promotion | 2.6 min |
| 10:34:34 | Release published | 56 min |
| 10:36 | Local `engram update -y` still reported 3.13.1 (discovery cache) | |

The single `test` job ran these steps (main push run 47084774631):

| Steps | Time |
|---|---|
| Setup, checkout, Python, dependencies, display probe | 1.5 min |
| Consistency checks | 0.3 min |
| Unit tests (`pytest _sys/tests/unit`, serial) | 7.2 min |
| Bootstrap managed Python and the six Windows proofs | 3.5 min |

## 3. Root causes (MECE)

Every minute of delay falls into one of these classes:

| # | Class | Cause | Waste per release |
|---|---|---|---|
| R1 | Compute inside one job | Unit tests run serially on 4 vCPU; the 3.5 min Windows proofs wait for unit tests although they do not use their results | ~6 min per CI cycle |
| R2 | Redundant runs | The same tree is tested up to 3 times: PR, `main` push, tag gate | 13 min on the critical path (tag gate) |
| R3 | Serial release flow | Feature PR and release PR are separate CI cycles; the release PR also edits a test file by hand (`test_version_ssot.py`) | 13-15 min |
| R4 | Wait latency | Background watchers poll every 300 s; merge, tag and local update are separate manual steps | 3-8 min |
| R5 | Gate structure | `build-candidate` and the three gate jobs wait for `ci` although they only need the source tree | 2.6 min when R2 is not removed |
| R6 | Non-code pushes | Docs-only pushes to `main` (handoff and ledger) run the full 12 min Windows CI | Runner time; can delay a gate |
| R7 | After publish | `engram update -y` uses a TTL-cached core discovery, so the new release is not seen | Manual retry |

## 4. Design (revised after the cx.astra design review)

Review record: cx.astra returned NO-GO on the first draft (4 BLOCKER, 5 MAJOR). The fixes below adopt every finding. The verified-tree reuse (former S2) is dropped, see section 6.

### S1. Split CI into two parallel Windows jobs, and run unit tests with xdist (R1)

`.github/workflows/ci.yml` keeps one workflow and one `pytest` invocation (`test_doc_consistency.py:94` requires a single pass and an always-uploaded `contract-results.xml`), but splits the job:

```
unit (windows)          checkout, Python, deps, consistency checks,
                        pytest -n 4 --dist loadfile ... --junitxml=contract-results.xml,
                        check_required_tests.py, upload contract-results (always)
integration (windows)   checkout, Python, deps, display probe, remove runner Python 3.15,
                        bootstrap managed Python, the six Windows proofs in today's order
```

Both jobs start at once. No verdict job: `sandbox-gate.yml` `needs: ci` already fails when any called job fails, and the ship script (S4) requires every PR check to pass.

Required fixes and guidance:

1. **CP949 strict gate under xdist** (review BLOCKER 4). `conftest.py:98-128` identifies CP949 tests by marker during collection and records skips in `pytest_runtest_makereport`. Under xdist the controller does not collect, so it would see 0. Fix: each worker sends its marked node ids and marked skips (every report phase, including setup skips) to the controller through `config.workeroutput` in `pytest_sessionfinish`; the controller reads them in `pytest_testnodedown`, requires every worker to finish, the marked-id sets to be equal and non-empty, and zero marked skips. Serial runs keep today's path. Tests (`pytester`): marked test with a neutral name, setup skip, empty marked set, a crashed worker, each under serial and `-n 2`.
2. **Shared checkout writes** (review MAJOR 5). `test_winget_manifests.py:126-137,185-186` packages the real checkout and unlinks manifests. Under `loadfile` another file can read the checkout at the same time. Fix: stage the tracked inputs in `tmp_path` and package from there. Search the whole suite for other writes outside `tmp_path` (`os.chdir`, `Path.cwd()`, `unlink`/`write_text` on repo paths, `os.environ[...] =` without `monkeypatch`) and fix each the same way. Do not add a second serial `pytest` invocation.
3. **Worker count**: `-n 4` (the `windows-latest` vCPU count), not `auto`, so local runs on bigger machines prove the same layout. Lower it if peak memory on the runner exceeds 12 GB.
4. **History**: keep `fetch-depth` as today; `test_upgrade_gate_offline.py:61-72` needs historical tags.
5. **Integration ordering**: keep bootstrap, archive cache and wheel order exactly (`ci.yml:61-77,104-140`).
6. **Proof**: three consecutive local `-n 4` runs and one CI run with the same pass count, no new skips, and `check_required_tests.py` green.

### S2. Skip Windows CI for docs-only pushes to main (R6)

Add `paths-ignore: ["docs/development/**"]` to the `push` trigger of `ci.yml` only. GitHub runs the workflow whenever any changed path falls outside the filter, and always runs it when the diff is too large to evaluate. Pull requests and the `workflow_call` from the gate are not affected. No test or script reads `docs/development/` (checked 2026-12-03); add a unit test that fails when a test, workflow or `tools/` script starts reading it.

Edge cases: a commit that moves a file from code into `docs/development/` still changes the old path, so CI runs. Docs-only direct pushes are the only commits that reach `main` without a PR, and they cannot change code by definition.

### S3. Gate jobs start without waiting for CI (R5)

In `sandbox-gate.yml`: `build-candidate`, `clean-room-hosted`, `upgrade-gate` and `winget-smoke` no longer wait for `ci`. `clean-room-sandbox` (self-hosted) gets `needs: [ci, build-candidate]`, so the self-hosted runner never executes a candidate before CI passes (review MAJOR 6). `promotion.needs` adds `ci`. The bounded provider wait, frozen hashes and current-attempt checks stay as they are. `release_policy.json` and `release_evidence.py:138-190` need gate evidence from the current run, not same-run JUnit, so nothing else changes.

Proof: `workflow_dispatch` of the gate on the branch with a forced CI failure (a temporary env switch read by one test) must skip `promotion`; a normal dispatch must reach promotion's verification (it publishes only on `refs/tags/v*`).

Edge case (review MAJOR 9): the `engram-sandbox` concurrency group keeps at most one pending run, so a newer pending run (the weekly schedule, Friday 18:00 UTC = Saturday 03:00 KST) can replace a pending tag gate. Do not tag between Friday 17:30 and 18:45 UTC. If it happens, re-run the gate for the tag.

### S4. Ship script, watcher latency, local update (R4, R7)

`tools/release/ship.sh <pr> <version>` runs in the background and prints one result line per stage (review MAJOR 8):

1. Capture the PR head SHA first. Wait with `gh pr checks <pr> --watch --interval 30`; any failed check stops the script with the job name and a 30-line log tail.
2. Merge with `--squash --match-head-commit <head>`. On restart, read the merge SHA recorded on the PR instead of merging again.
3. Check that `_sys/core/version.json` at the merge SHA equals `<version>`.
4. Create the annotated tag on the merge SHA and push it without force. If the remote tag exists, continue only when its peeled commit is the merge SHA.
5. Find the `sandbox-gate.yml` run with event `push`, branch `v<version>` and that SHA (retry discovery for up to 3 minutes), then watch it with `--interval 30`.
6. Compare published asset names and digests with the candidate through the closure logic (`post_release_closure.py:110-135`), and report "published".
7. Separately, run `engram update -y --refresh --only engram` and verify the installed version. `--refresh` is required because core discovery is cached (R7).

A background watcher with suppressed output costs no model tokens, so its interval drops from 300 s to 30 s. Foreground status polling stays forbidden.

### S5. One-PR release (R3), process only

When the owner approves a feature together with its release, the release commit (version, changelog, release manifest, `test_version_ssot.py`) is added as the last commit of the feature PR. One CI cycle, one merge, one tag. The release manifest hashes working files (`build_package.py:263-288`), so any later review change must regenerate the release commit (review MAJOR 7). When the release is approved later, a release PR is still used. No code change: automating the bump is not worth its risk at one release per day.

## 5. Expected timeline after the change

| Step | Time |
|---|---|
| PR CI: max(unit with xdist, integration ~5 min) | ~5 min |
| Merge and tag (script, 30 s polling) | < 1 min |
| Gate: CI (~5 min) in parallel with build and three gates (~2.5 min), then promotion (~1.3 min) | ~6.5 min |
| Total, release PR to published | ~12.5 min (was 32) |
| Feature PR with the release commit, to published (excluding review) | ~12.5 min (was 57) |

## 6. Rejected options

| Option | Why rejected |
|---|---|
| Verified-tree reuse (skip CI on a tree that already passed) | Safe only with trusted producers (protected `main` pushes, attempt-qualified markers, job-level checks; review BLOCKERs 1-3). The `main` push CI and the tag gate start within seconds of each other, so a trusted-producer reuse saves runner minutes but no wall-clock time. |
| Matrix sharding of unit tests | Needs a JUnit merge and breaks the single-pass contract test; xdist gives the gain first. |
| Auto-merge with a required-check ruleset | The ruleset would also block owner-approved docs-only pushes to `main`; the script gives the same latency. |
| Tag-on-merge workflow | A tag pushed with `GITHUB_TOKEN` does not trigger the gate, and the tag is an owner approval point. |
| `paths-ignore` on pull requests | PR CI is the review evidence; keep it complete. |

## 7. Slices, order and owners

| Slice | Content | Writer |
|---|---|---|
| A | S1 (ci split, xdist, CP949 controller aggregation, shared-write fixes) + S2 + S3 | peer cx.effort in its own worktree; lead runs the full suite once |
| B | S4 `ship.sh` + operating-rule update | lead |

Review: cx.astra on the final diff (consequential). The ag family is resting today. Proof: the PR itself runs the new `ci.yml`; a gate `workflow_dispatch` on the branch proves S3; the next release records the timeline in its receipt.

## 8. Local test loop (lead and peers)

Measured 2026-12-03: `pytest _sys/tests/unit -n auto --dist loadfile` on a 12-core host, while another repository ran `pytest -n 6` on the same host, reached 99% after about 15 minutes with several failures, lost worker gw2 ("node down: Not properly terminated") during the pack-venv relocation tests, and then hung for 45 minutes until it was stopped. So xdist is not safe here until slice A's isolation fixes land, and the serial suite stays the acceptance run until then. Review: cx.astra (workspace review, same day).

| # | Inefficiency | Fix | Edge cases |
|---|---|---|---|
| L1 | Heavy suites from several repositories run at once on one host | One heavy suite at a time per host: the lead runs a full suite only when no other full suite runs (`Get-CimInstance Win32_Process` check for `pytest`), and peers never run full suites | A peer's targeted run may overlap; keep it under 2 workers |
| L2 | Whole-suite reruns for small changes | Peers run the changed test modules plus modules that import the changed code, with `-x`, then `--lf`. The lead runs the full suite once per PR | Shared fixtures (`conftest.py`) or `_sys/core` helpers used widely mean a full run |
| L3 | Slow proofs mixed into the fast loop | Register a `slow` marker for measured expensive tests (venv creation, interpreter copies such as `test_pack_first_install.py`, pack-venv relocation). Fast loop: `-m "not slow"`. Full run and CI: everything | Contract tests in `release_policy.json` must stay in the full run; `check_required_tests.py` proves it |
| L4 | xdist hazards (crash, hang, shared checkout writes, CP949 aggregation) | Slice A fixes; then measure serial, `-n 2` and `-n 4` on an idle host with `--durations=20` and peak memory; add `--timeout` per test (thread method) so a hang fails instead of blocking | A worker crash must fail the run, never pass silently |
| L5 | Repeated environment setup | Reuse one dev venv per interpreter and `requirements-dev.txt` hash (the existing `engtest` venv); recreate only when the hash changes | Install, relocation and offline proofs keep using fresh `tmp_path` destinations |
| L6 | Leaked temporary folders (`engram-release-trust-*`, 42 on one day) | Short per-run `TMP`/`TEMP` under `D:\Engram2\_sys\data	emp\<run>` deleted after the run; find the caller that leaves `pack_update_catalog.py:91` folders | Windows file locks: close subprocess handles before cleanup |
| L7 | Windows Defender scanning of temp and venv trees | Measure first; an exclusion for the scratch folder needs owner approval | Never exclude the repository or download folders |

## 9. Backlog (EDGE, not in this change)

- `engram-release-trust-*` temporary folders: 42 empty folders were left under `_sys/data/temp` on 2026-12-03 (`_sys/core/pack_update_catalog.py:91`, `TemporaryDirectory`). Find which caller leaves them and clean them up.
- Split `integration` further only if it remains the critical path after measurement.
