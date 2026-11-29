# Keep installed Python generations out of core release inputs

The portable package collector excludes the installed `_sys/env/python-versions`
and `_sys/env/python-envs` namespaces. It excludes the reserved `_sys/AI`
namespace until static AI sources have an explicit approved allowlist.
Matching uses Windows-compatible case folding. The existing general data
exclusions continue to exclude wheel caches, locks, registries and backup ZIPs.

A packaging test plants synthetic files in the excluded roots and verifies
that the published input list still includes the static lifecycle module
and reviewed defaults. The existing legacy interpreter exclusion still applies. No actual
installer or release was published for this check.

The [combined Windows CI job](https://github.com/greatgc-flow/Engram/actions/runs/46211455420/job/141185904329)
passed at `bc3139b0d8fb83d71b1c0e55b10b51570af12174`. The package input
regression, native app patch transition, offline restore and replacement
adoption passed in the same run, with 2,656 unit tests and 154 subtests.
