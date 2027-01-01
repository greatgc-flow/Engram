# Part B · Native and npm installation reliability

HEAD is 8c2cc317. The tp3 paths below refer to the snapshot in
the branch `wip/component-coverage` (may differ in line numbers). All three review faults reproduced at
HEAD. The current install paths use the HEAD exchange inside the writer gate.

| Fault | HEAD with probe | Work in tp3-final | Still missing |
| --- | --- | --- | --- |
| Review 2 · Failed live check and locked reversal | Yes. `_sys/core/provisioner.py:892` checks staging only. `:973` moves settings and `:1002` publishes the receipt. The probe returned success, and the next ensure accepted the candidate. | `:948` stages the receipt, `:967`–`:985` reverse settings and the swap, and `:1035`–`:1050` run live checks before backup commit. A locked reverse move still left the candidate receipt live after an error. | Keep the exchange pending until all checks pass. Every fast path needs to detect pending recovery even if the backup has no settings left. Cover a failed reverse move followed by a second ensure. |
| Review 3 · Fresh runtime with no launcher | Yes. `_sys/core/provisioner.py:1571` substitutes the receipt when no bin is declared. The empty archive passed install and postcondition. | `:821` and `:1035` require a live path and `:1037` checks version output when available. `:1795` still accepts the receipt as a path. | Use a real launcher for verification and postcondition. Report an unverified version only after verifying the launcher. |
| Review B omission · Current Git receipt with both launchers missing | HEAD checks the generic receipt fast path before `cmd/git.exe` or `bin/git.exe` (`_sys/core/provisioner.py:1187–1198`). The shipped declaration with a matching receipt and no launcher returned `already_current` at HEAD and in the tree. | The tp3 live check addressed the fresh-install case. | Require a real launcher on the current-install fast path too. |
| Review 3 · Wrong versions in ordinary installs | HEAD relies on declared canaries at `_sys/core/provisioner.py:892` and `:1423`. It does not universally check installed versions. | `:914`–`:937` and `:1037` check native output. `:1578`–`:1587` check the npm package version and shim before receipt publication. | Share the install and update version checks. Cover absent version probes and npm failure after package or shim writes. Part A keeps the checks for an explicitly selected version. |
| High · Broken receipt-less npm binding after Node swap | Yes. `_sys/core/provisioner.py:1208`–`:1219` check only two receipt-backed peers and warn on failure. The receipt-less fixture was never checked. | `:1042`–`:1048` turn failing canaries into exchange failure and look beyond the two named peers. The receipt filter still excludes other installed copies. | Verify the installed bindings in the resolved npm write set, including packages and shims without receipts. Complete verification before committing the exchange. |
| Receipt write or commit fails after native swap | Present in HEAD ordering at `_sys/core/provisioner.py:1002`–`:1005`. | `:948` stages the receipt. `:967` and `:1050` provide restoration and finalization. | Make receipt publication and pending recovery agree even if restoration or finalization fails. Keep the user's settings recoverable. |

The tp3 snapshot also contains the fault fixtures for settings moves, Node
bindings, live version mismatches, and interrupted commit. The npm retry
queue is covered in Part A. Recovery of partial npm installs remains in S3.

The lead accepted replacement of a delegated launcher in place between preview and confirmation. A hand update has the same gap. The writer rechecks pin, in-use, declared owner and launcher path under the lock.
