# Engram app maintenance

An exact update must be at least as safe as the same update by hand with pip, npm or the tool’s own installer. Preserve working copies and prevent accidental pin changes. Maintenance starts on an operator command and retains the existing preview and approval requirements.

## S1 · Read-only view

Ship bare `engram apps check` first as a standalone read-only change. Show every known tool and installed copy, with installed and available versions, scope, consumers, and reasons writes would be blocked. Reuse catalogue IDs and owner observations. Show `unknown` when observation fails. Preserve `check --add/--feature` and environment preview.
Read local `data/state/tool-consumers.json` under the state root. Project labels contain canonical `ID@scope` keys, for example `{"Example project":{"sample-lint@shared":{"pin":"2.4","tell_first":true,"hold":"release rehearsal"}}}`. An absent file means no declarations. Unreadable or invalid declarations block writes. Show pins, hold reasons and notice requests in the view and plans.
Example row for `engram apps check` · `sample-lint | shared | installed 2.4 | available 2.5 | Example project (pin 2.4) | blocked pending an explicit exact selection`.

## S1 · Writer checks

Once the view ships, route every writer through one `consumers.refuse(targets)` under the existing writer lock, after resolving the full write set and before its first live mutation. Resolve aliases, package names and shared bindings to canonical installed IDs and scopes. Compare declarations, versions, bytes and bindings before and after, including dependencies, removals and same-version replacements. Refuse unresolved affected scopes or target versions.
Read current declarations under the lock. Each affected pinned or held copy requires the operator’s explicit scoped identity and exact target version. Inferred versions confer no permission. Keep the declarations and existing approvals. Direct or filtered ensure takes or inherits the writer lock.
- Picker and approved apply · `_sys/core/apps_cli.py:724,872` and `_sys/core/apps_store.py:415`. Include settings import and its generation switch at `apps_store.py:591,618`.
- Update, deploy and standalone declaration apply · `_sys/core/updater.py:278,839–865`, `_sys/core/provisioner.py:1589`, and `_sys/checks/check_tool_updates.py:496,565,641`. When a core overlay can change an effective fallback declaration, acquire the same writer lock in the process that publishes it and revalidate the write set, current declarations and installed bindings there. Apply S1 at the live boundary. Refuse that overlay when the helper cannot perform the check. Test a declaration change after handoff.
- Extra Python patch and install · `_sys/core/updater.py:803` and `_sys/core/python_install.py:207,277`. Include embedded virtualenv and baseline pip writes at `_sys/core/provisioner.py:1697–1726`.
- Manual update · `_sys/core/manual_update.py:71` before the wanted version or history is written. Recording an observation at line 131 changes only the receipt.
- Deferred and direct ensure, including npm and peer self-update · `_sys/core/provisioner.py:339,997,1068,1246,1413`. Cover the S3 adapter at its write boundary.
- Repair, rebuild, resume and restore · `_sys/core/repair.py:297–322,700,789–821` and direct folder restore at `_sys/core/backups.py:817–820`.
- Main environment and pip environments · `_sys/core/main_venv.py:749` and `_sys/core/apps_environment_ops.py:743`. Include legacy rebuilds reached through repair or deploy.
- Gate Python app rebind (`_sys/core/python_rebind.py:172–179`) and rollback-app (`_sys/core/python_app_rollback.py:95–101`) in journal preparation, managed pack apply (`_sys/core/pack_apply.py:403–422`) in its transaction, and pip generation retirement (`_sys/core/apps_environment_ops.py:899–908`) at its locked rename. Include affected packages and launch bindings, and probe for processes still using a generation selected for retirement. Test each route with a declared pin or a running copy.

Under the lock, probe the resolved executable, launchers and affected prefixes immediately before each target’s first live write or manager launch. Replace the fail-open probe at `_sys/core/provisioner.py:1177–1230`. An active match, missing mapping (including gh and ripgrep), unavailable inspection or relevant unreadable process identity counts as in use. Only an explicit, approved `--allow-in-use ID@scope` for that copy overrides the refusal. `--force` confers no override.
Stage and canary before the probe for an Engram exchange. A process can start in the few seconds of exchange. Verify the resulting binding and restore the saved revision if the exchange or verification fails.
Journaled rollback restores the before-image. When either `engram apps recover resume` or `engram repair --resume` would replay a forward write, enforce the same pin and in-use checks under the shared lock at the replayed write boundary. Require rollback and a fresh preview when the journal cannot establish the reviewed target and approval. Test both commands after adding a pin or starting the affected copy. For a batch, revalidate each target after earlier commits, stop on failure and report completed, failed and untouched targets.

### Commands and approval

Keep Boolean `--update` and `--rollback` and the current apply arguments. Parse `--add ID@scope=VERSION` and repeatable `--allow-in-use ID@scope` in update and rollback plans. Route exact selections ahead of catalogue graph lookup (`_sys/core/apps_plan.py:22–47,119–126`).
Bind explicit selections, overrides, target kind, full write set, before and after versions, applicable declaration observations, and the exact handoff or retained revision to the approved plan digest. Re-resolve under the lock, refuse drift, and dispatch the verified plan to the existing owner or the S2/S4 adapter (`_sys/core/apps_store.py:415–452`).
```text
engram apps plan --update --add sample-lint@shared=2.5 --write-plan review.json
engram apps apply --plan review.json --approve <digest>
engram apps plan --rollback --add sample-lint@shared=2.4 --write-plan undo.json
```
Print the full apply command with the actual digest. A blocked preview prints the reason and exact retry command and produces no executable plan. Where a writer cannot express an exact selection, print its plan/apply route. A refused apply needs a fresh plan to record any in-use override.

### Before the first live use

Record and enforce the active holds in the private operator notes, which are not published. Keep held copies blocked until the stated clearances, including indirect changes and degraded or missing bindings. Complete the required notices and coordination before the affected change and its approval. Leave owner-managed versions and locked project copies with their owners. Exact selection acknowledges an ordinary pin or hold only after these first-use conditions are met.

## S2 · Tools maintained in place by their own manager

Reuse the approved envelope and the observation conventions in `_sys/core/apps_handoff.py:55–63,163–223`. The MSI handoff stages and reveals installers. Add one launch adapter for the two managers. Preview the exact command, installed identity, scope, target and supported reverse command or `none`. Use the resolved manager executable and argument vector. Keep credentials in the manager’s configuration.

| Manager | Installed | Available | Exact update | Exact reverse |
| --- | --- | --- | --- | --- |
| uv tool | `uv tool list`, receipt and live binding in the same tool directory | Exact eligible version from the receipt’s source for its interpreter | `uv tool install --reinstall NAME==VERSION` with verified receipt options | Same recipe for the prior version when available and replayable, otherwise `none` |
| WinGet | Exact package ID, source and scope from `winget list` and installed product metadata | Eligible exact version from `winget show --versions` and a matching manifest | `winget upgrade --id ID --exact --source SOURCE --scope SCOPE --version VERSION --disable-interactivity`, with reviewed `--architecture` and `--installer-type` selectors where relevant | Verified in-place command to the prior version if supported, otherwise `none` |

Bind the exact resolved versions and launcher changes to approval. Launch only if the reviewed uv command and its verified inputs constrain the live write to that closure and those bindings. Use observation only if the manager can resolve differently. Test a transitive version changing between the approved resolution and launch. Preserve the sources, extras, interpreter and launcher settings. Admit only a proven same-copy in-place operation. Report observations alone if identity, installer or options cannot be verified, or selection can differ from the reviewed target.
Immediately before launch, recheck that executable, installed copy and exact eligible target, then apply S1. Reread the same installed version and binding and verify affected pins after the manager returns. Report the observed outcome. Interruption, reboot before verification or inconclusive observation yields `uncertain, check again`. Re-observe and require a fresh preview before retry or reverse.

## S3 · npm root

Use the [npm design](design-npm-v4.md) and exchange requirements recorded there for Claude Code and Codex. S1’s immediate probe is the sole in-use guard at the managed write boundary, covering raw shims and the entire prefix on Node maintenance. On refusal, print the applicable environment or runtime preview command and arguments.
Reuse environment preview/apply, the corrected shared exchange and `env_ops`. Preserve ownership boundaries, exact closure, offline replay, hook/import rules, residue census, staged and live launcher checks, and existing main-Python settings and approved reverse steps.
For Node, stage and verify the entire prefix, including unowned residue, with the intended runtime. Journal the intact runtime and prefix, swap paths, receipts and record before same-volume renames. Check live launchers before publication and durable commit. Use the stable runner on unchanged base Python to recover interrupted renames or failed record publication or flush. Retain the journal and both trees and report the blocked path if restoration fails.

## S4 · Provisioner update and undo

Node (`nodejs`), Git and PowerShell (`pwsh`) use runtime entries, while gh and ripgrep use tool entries in `runtimes.json`. Use the existing main or pip environment reverse plan for uv when executable and package ownership match. Standalone uv is report-only until its installed binding and acquisition route are proven (`_sys/defaults/apps.json:457–460`).
The provisioner’s backup registry retains the replaced tree and the new tree receives its receipt after the swap (`_sys/core/provisioner.py:881–889,914–960`). Moving preserved paths can leave the retained tree incomplete, including Node’s npm prefix. Update publishes wanted versions before deploy (`_sys/core/updater.py:839–865`, `_sys/checks/check_tool_updates.py:557–572`). Undo needs a verified complete tree paired with the effective declaration.
Use one recoverable directory transaction for each forward update and each approved reverse. Stage and verify before the first live move. Journal the complete trees, receipts, and exact before-images or recorded absences of affected declarations and records, including artifact metadata and the prior override or fallback state. Publish the covered wanted version inside the transaction. Keep unrelated declarations intact and refuse drift that makes the previous effective version unreproducible.
Use the existing writer lock, directory-step journal and stable runner. Verify the installed version, launchers, final binding and next ensure choice before durable commit. On pre-commit failure restore the starting revision, including its declaration, receipts and records. If blocked, retain both trees and the journal, name the blocked path and print `engram repair --rollback`. Register the provisioner journal with `engram repair --rollback`. Reconstruct its reverse steps from journaled paths and expected states on unchanged base Python before tool diagnostics. Test the printed recovery command in a fresh process at each interruption point before durable commit.
Pin the verified retained pair in the backup registry while undo is offered (`_sys/core/backups.py:433,506–521`). Offer a new approved exact rollback plan for a verified pair. One apply restores the tree and wanted version together. Otherwise show `undo unavailable`. For Node undo, compare the current npm prefix, receipts and root record with the saved post-update state. If they changed, show `undo unavailable` for that retained pair. Test a successful npm root change followed by a Node undo preview.

## Delivery and tests first

| Order | Estimated implementation | Test before enabling |
| --- | --- | --- |
| S1 view alone | ~90–130 lines, 1–2 days | Bare view, unknown observations, absent/damaged declarations and unchanged legacy options. |
| S1 writer checks | ~540–760 lines, 5–8 days | Every writer, filtered deploy by alias, indirect and same-version changes, declaration drift after preview, denied probe at write, attempted forced bypass, forward resume, and batch revalidation after an earlier commit. |
| S2 | ~340–480 lines, 4–6 days | One exact same-copy fixture per manager before enabling writes. Check uv closure and pins, WinGet selectors, reverse availability, interruption and verification mismatch. |
| S3 | ~580–700 lines, 5–7 days after the corrected shared exchange | Neighbour bindings and residue, live shim failure, interruption after each tree rename, and locked rename or record publication. |
| S4 | ~450–640 lines, 5–8 days, with Node after S3 whole-prefix recovery | Forward and reverse interruption between tree, declaration and receipt writes, locked publication, missing backup and next ensure selection. |

Models and fonts remain on the backlog. See [moved.md](moved.md) for inventory dispositions.
