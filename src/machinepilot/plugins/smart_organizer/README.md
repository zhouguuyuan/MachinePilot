# SmartOrganizer

Apply deterministic rules first, traversing metadata/MIME within bounds. classify_unknown may request an authorized Runtime for unknown items. Models propose root-relative moves only; file contents require separate read_content. Controlled no-replace atomic moves, identity checks, and durable undo preserve conflicts, out-of-scope objects, and changed files, without cross-filesystem copy-and-delete.

Write permission is required; undo additionally needs restore, classification needs ai, and online Runtimes need network. Use `mach plugin schema smart-organizer` → `mach plan ID` → `mach run ID --apply` → `mach task undo RUN_ID --resource ID`. Attempted classifications are cached by unknown input/Runtime; failures are not replayed each tick.
