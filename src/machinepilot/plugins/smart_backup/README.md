# SmartBackup

Reuse restic for init, operate, snapshots, check, restore, and retain. Sources are read-only; backup targets and restore parents require explicit read_paths/write_paths, with existing parent directories for target mounts. Passwords use password_env or restricted password_file references, never policy plaintext.

Inspect `mach plugin schema smart-backup`; `mach run ID --action check --apply` uses the same executor. Restore creates only a new nonexistent directory, optionally selecting recorded snapshots through snapshot_id, without overwriting original data. SQLite uses online backup; unknown database consistency blocks rather than being guessed. Retain/prune require separate permanent-deletion permission. Missing dependencies remain unavailable; cloud repositories are not configured automatically.
