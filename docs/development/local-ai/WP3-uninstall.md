# Preserve managed Python paths during core uninstall

The existing core uninstaller keeps its allowlist. Detection of the Python
registry, extra build directory or managed environment directory protects
the complete `_sys/env` and `_sys/data` roots. This preserves retained
interpreters, local dependency locks, offline artifacts and recovery ZIPs
while reference coverage is incomplete. The presence of the registry is
enough even if the file is corrupt. Orphaned managed directories including
the reserved AI application tree are sufficient to protect the roots. Explicit personal-data purge
keeps its documented scope.

The Windows helper repeats the existence check after the parent exits. It
refuses a stale removal plan that targets either protected root before file
removal, and skips recursive empty-directory pruning when protected state
exists. Legacy installations without these managed paths use the existing
removal targets. Planner tests are read-only. The native helper refusal
test operates solely on a disposable synthetic tree.

This guard protects shared runtime assets. App-only uninstall, service stop
and restart coordination, and authoritative interpretation of references
remain separate lifecycle gates.
