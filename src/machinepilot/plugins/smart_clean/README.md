# SmartClean

Use bounded metadata rules for ordinary temporary directories: trash is atomic recoverable quarantine, and archive uses an in-root version directory. Unknown new directories remain withheld until layout approval and a new preview. Resource permissions, never policy text, authorize actions. Same-filesystem moves do not reclaim space; restoration preserves conflicts.

Inspect fields with `mach plugin schema smart-clean`, then use `mach plan ID` → `mach run ID --apply` → `mach task undo RUN_ID --resource ID`. Requires trash or archive+write; undo additionally needs restore. Existing T-C policies retain their original JSON and established restricted systemd entry points. Their permanent deletion cannot be recovered through ordinary undo.
