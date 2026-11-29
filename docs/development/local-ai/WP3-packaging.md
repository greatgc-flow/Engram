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
