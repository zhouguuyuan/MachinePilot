# SmartDependency

Inventory apt/uv/pip/npm and known CLIs read-only. Explicitly authorized uv/pip/npm project updates resolve and validate in independent candidate copies/environments. Write-back requires successful registered validation and unchanged source HEAD/manifests/locks. Undo records are retained; production venvs are not replaced and lockfiles are not bypassed.

Requires read_content+dependency_update; online resolution also needs network, and undo needs restore. Inspect package/version targets, registered validation commands, and budgets with `mach plugin schema smart-dependency`. Missing tools, offline state, and unknown installers are explicit. Without an installer contract, apt and global CLIs are not updated automatically; version inventory is never reported as a completed upgrade.
