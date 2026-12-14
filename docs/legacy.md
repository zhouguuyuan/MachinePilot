# Established engines, migration, and compatibility

[Project overview](../README.md) · [Platform and SDK](platform.md)

This guide is for existing Clean/Git deployments and compatibility consumers. New installations should start with the README's read-only health example, without T-C/T-G installation or migration. Deletion, publication, and deployment require the relevant resource authorization.

## Complete Clean engine

```bash
mach clean --help
mach clean list
mach clean status
mach clean schema
mach clean preview POLICY_ID
mach plan clean:POLICY_ID

# Actual cleanup of an existing enabled policy; may permanently delete data.
mach clean run POLICY_ID --apply
# Equivalent unified route.
mach run clean:POLICY_ID --apply

# Discovery creates disabled proposals, without implicit enablement or model calls.
mach clean enroll /exact/cache/path
mach clean enroll /exact/cache/path --register
mach clean enable POLICY_ID
mach clean enable POLICY_ID --off
```

`mach clean --help` lists public commands, including install/restore, dispatch, activity, refresh, serve, and system maintenance. Web defaults to **http://127.0.0.1:8787/** with same-origin/token protection. Page actions submit requests to a restricted service; the Web process does not gain write access to managed directories. A timer dispatches each minute from the same registry; previews do not postpone actual cleanup due times.

**Most complete-engine session, cache, and domain cleanup permanently deletes data. `mach clean restore` restores deployment, not deleted files.** Use the ordinary-resource interface below for recoverable quarantine.

System maintenance installs its script only from the MachinePilot package and retains existing root-owned `/usr/local/libexec/t-c-system`, `/etc/t-c`, `/var/lib/t-c`, and `t-c-system.*` facilities. These compatibility paths are not old-source dependencies. Do not reinstall or repeat initial reclamation merely to rename them.

```bash
# Initial installation only, with explicit authorization for one-time reclamation.
mach clean system-install
# After initial reclamation: repair read permissions/inventory only, never repeat it.
mach clean system-finish
```

An installation marker proves neither current reclamation success nor a running timer. Unreadable markers remain unverified. Administrator authentication belongs in a real terminal; never provide passwords to a model. Upgrade recognition accepts both the original installed-program marker and the English header while retaining root ownership, regular-file, and write-permission checks.

## Complete Git engine

```bash
mach git --help
mach git status
mach git service-status
mach git logs
mach git run --dry-run
mach plan git:owner/repo
mach git pause
mach git resume

# Uses real models under per-repository policy; maintain may create/merge PRs.
mach git run --repo owner/repo
# Equivalent explicit execution route.
mach run git:owner/repo --apply
```

Original public commands such as init, discover, doctor, and verify are under `mach git`. `config-refresh` generates TOML and verification hooks from existing policy only; it neither discovers repositories nor recreates authorization. Never substitute init for migration.

`git/policy.json` is authoritative. Generated `baton.toml`, `publish-baton.toml`, and `verify/*.sh` should not be edited manually. Verification hooks enter `mach git verify`; managed clones/worktrees, default branches, allowed paths, publisher, CI, and deployment SHA checks retain the established state machine. The default native Bash sandbox and explicit per-repository opt-out remain unchanged. Permission denials freeze tasks without automatic retry or provider switching.

A dry run proves only that the real engine consumes configuration and lists plans. It does not prove repairs, CI, merges, or production deployment. Service scheduling is not business-outcome acceptance either.

## Configuration and state

| Content | Default location |
| --- | --- |
| Platform resources / Runtimes / providers | `~/.config/machinepilot/resources/*.yaml`, `runtimes.yaml` |
| Extension installation / enablement | `~/.local/share/machinepilot/extensions/`, `~/.config/machinepilot/extensions.json` |
| Platform queue / history / metrics | `~/.local/state/machinepilot/runs.sqlite3` |
| Resource-private state / undo records | `~/.local/state/machinepilot/resources/RESOURCE_ID/` |
| v0.1 quarantine / simplified-review resources | `~/.config/machinepilot/registry.json` |
| Complete Clean policy source | `~/.config/machinepilot/clean/registry.json` |
| Complete Git policy source | `~/.config/machinepilot/git/policy.json` |
| Clean state | `~/.local/state/machinepilot/clean/` |
| Git state, tasks, budgets, worktrees | `~/.local/state/machinepilot/git/` |
| Independent Git runtime | `~/.local/share/machinepilot/runtimes/git/` |
| Migration / rollback record | `~/.local/state/machinepilot/migration.json` |

XDG_CONFIG_HOME / XDG_STATE_HOME / XDG_DATA_HOME are respected. `--home DIR` isolates configuration, state, and runtimes into `DIR/config`, `DIR/state`, and `DIR/data` for tests/demos. Never commit private configuration, logs, credentials, clones, or model authentication to source.

```bash
mach status
mach resource list
```

Complete policies derive resource views as `clean:ID` and `git:owner/repo`, not another editable simplified copy. Paths managed by complete plugins cannot join an ordinary-resource queue or acquire duplicate review/cleanup scheduling through legacy resources.

## Migrate an existing T-C / T-G deployment

For complete existing local deployments, use the commands below. Source users can substitute `python3 -I mach.py` for `mach`.

```bash
mach migrate preview --tc-root /path/to/T-C --tg-root /path/to/T-G
mach migrate apply --tc-root /path/to/T-C --tg-root /path/to/T-G
mach migrate status
mach migrate rollback
```

Preview changes no service. Apply performs a real switch:

1. Check target conflicts, original entry-point/unit ownership, and the platform Git runtime. Save original scheduling and recovery material.
2. Disable old `t-c-cleanup.timer` and `git-steward.timer`, and stop old Web. Active work or lock conflicts prevent relocation; never force-kill potentially publishing tasks.
3. Rename policy/state on the same filesystem, preserving due times, budgets, freezes, and issue/PR/deployment intent. Repair managed pointers with `git worktree repair` and relocate specific active draft fields, without rewriting historical logs or idempotency markers.
4. Generate Git configuration and `mach-clean-*` / `mach-git.*` units, validate syntax, migrate exact domain-GC helper commands and sandboxes, and preserve root system-maintenance facilities.
5. Install the unified entry point, check read-only Web and the Git dry run, copy the original Git persistent-timer timestamp, and restore equivalent scheduling according to original enablement. Migration itself never manually triggers cleanup, models, pushes, or deployment.

Automatic migration currently requires complete T-C timer/Web and T-G service/timer deployments, the default user-unit directory, and same-filesystem state. Different layouts block explicitly rather than being guessed. Existing targets are never overwritten. Isolated `--home` apply/rollback also requires explicit `--user-root` to avoid real user-service changes.

Failures retain their errors and attempt rollback. Rollback never reverts business commits, retries deployment, or erases tasks. Active new work or changed entry-point/unit ownership blocks destructive rollback until completion or reconciliation. After successful rollback, apply may run again; previous failure records are retained separately. Old source remains, but configuration/state have moved; daily use must go through mach or compatibility forwarding commands.

### First enrollment of disabled domain policies

After the original owner finishes active work and supplies a canonical inactive restricted domain unit:

```bash
mach clean prepare DOMAIN_ID
mach clean enable DOMAIN_ID
mach clean install
```

Prepare creates only registered, disabled domain apply/preview helpers. It never executes them, enables policies, stops old timers, or records adoption. Active services, one-time lists, broad writable scopes, and extra execution hooks are refused. Enable still requires a real successful preview; install then adopts scheduling. Do not run this sequence while the original owner has in-flight work.

The unified console requests existing Clean execution through `mach clean request ID [--apply]`, reusing the restricted systemd executor instead of deleting from Web.

## Ordinary temporary directories: recoverable quarantine

This demonstration handles only a newly created temporary directory:

```bash
DEMO=$(mktemp -d)
mkdir "$DEMO/tmp"
printf 'Recoverable demonstration file\n' > "$DEMO/tmp/example.txt"
touch -d '20 days ago' "$DEMO/tmp/example.txt"
mach --home "$DEMO/control" init
mach --home "$DEMO/control" resource add clean demo "$DEMO/tmp"
mach --home "$DEMO/control" plan demo
mach --home "$DEMO/control" resource authorize demo --trash
mach --home "$DEMO/control" resource enable demo
mach --home "$DEMO/control" run demo --apply > "$DEMO/run.json"
mach --home "$DEMO/control" history
RUN_ID=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$DEMO/run.json")
mach --home "$DEMO/control" restore "$RUN_ID"
```

Without apply, execution is preview-only. Ordinary files move atomically into private `.machinepilot-trash/<run_id>/` under the root. No cross-filesystem copy-and-delete, recursive directory deletion, or overwrite on restore. Symlinks/hardlinks, common credentials, databases, and special files are skipped. Register only temporary directories explicitly safe to quarantine, never project roots, entire HOME, or production data.

**Same-filesystem quarantine does not reclaim space; automatic permanent trash emptying is not implemented.** After interruption, restore with the original cleanup run_id and reconcile identity. Partial/incomplete is not completion. SQLite stores history, cache, and quarantine facts; JSON remains policy truth.

`policy propose ID` generates a disabled draft offline. Acceptance validates it and still leaves it disabled, requiring reenablement. With a selected Runtime, proposals send only aggregate metadata, not paths or contents, and can suggest retention days only.

## v0.1 JSON compatibility: Runtimes and simplified review

Use only for temporary/independent repositories not owned by the complete Git plugin, never as a second production-maintenance entry point.

```bash
# External-protocol demonstration without a real model.
python3 -I -c 'import json,sys; from pathlib import Path; print(json.dumps({"kind":"external","argv":[sys.executable,"-I",str(Path("examples/fake_runtime.py").resolve())]}))' > "$DEMO/runtime.json"
mach --home "$DEMO/control" runtime add fixture --config "$DEMO/runtime.json"
mach --home "$DEMO/control" resource add git demo-repo /exact/test/repo --runtime fixture
mach --home "$DEMO/control" resource authorize demo-repo --ai
mach --home "$DEMO/control" resource enable demo-repo
mach --home "$DEMO/control" run demo-repo --apply
```

External Runtime stdin is `{task, context, output_schema}`. stdout is one JSON object requiring output, with optional provider/model/usage/cost_usd. Logs go to stderr; missing usage remains null. Timeout cleans up the process group; failure never automatically changes account/model and replays. External programs in this old JSON compatibility interface have current-user permissions, not an OS sandbox. New YAML platform resources use independent bwrap Harness sandboxes; do not confuse the two.

Claude Code accepts `{"kind":"claude","timeout_seconds":120}`, reusing CLI authentication without copying credentials. The ordinary adapter disables tools, extra MCP, and custom capabilities and checks actual success, structured output, and denials. AI permission explicitly authorizes outbound input, not free usage; common-credential filtering is not comprehensive DLP.

Simplified review covers only the latest commit and tracked-file differences from HEAD, never complete history, tests, or publication. Over-budget results are incomplete, changed inputs are stale, and unchanged inputs may be cached. A passing fake Runtime is not real AI-review acceptance.

Initial `import tc/tg` and `policy propose --tc-tool` remain offline compatibility tools, **not production entry points after complete migration**. They neither adopt the complete maintenance state machine nor expand permissions.

## Scheduling and failures

Migrated complete plugins use services such as `mach-clean-cleanup.timer`, `mach-clean-web.service`, and `mach-git.timer`. Git retains original periods, random delay, resource limits, and timeout. Original independent domain timers are not reenabled.

Ordinary resources can use `mach schedule render ID --output DIR`, rendering only without installation/enablement. Never add an ordinary timer for a path owned by a complete plugin. New live scheduling, paid models, remote publication, and deletion scope require explicit authorization.

- Partial: data is preserved; inspect conflicts and history.
- Incomplete: narrow scope or explicitly adjust budgets; no silent truncation.
- Exit 75: resource/lock contention; preserve current state.
- Unverified/blocked: neither success nor absence. Follow actual errors rather than repeating execution or disabling sandboxing.

## Targeted verification

At most three test files per batch; do not run the parallel upstream suite:

```bash
python3 -m pytest tests/test_core_clean.py tests/test_runtime_git.py tests/test_migration.py --basetemp="$(mktemp -d /tmp/mach-test.XXXXXX)/cases"
python3 -m pytest tests/smart_clean/test_core.py tests/smart_clean/test_management.py tests/smart_clean/test_web.py --basetemp="$(mktemp -d /tmp/mach-clean.XXXXXX)/cases"
python3 -m pytest tests/test_legacy_schedule.py --basetemp="$(mktemp -d /tmp/mach-legacy.XXXXXX)/cases"
# Git regression: Python 3.15, one unittest file, explicit project src rather than old T-G source.
python3.15 -I -c 'import sys,runpy;sys.path.insert(0,"src");sys.argv=["tests/smart_git/test_deploy.py","-v"];runpy.run_path(sys.argv[0],run_name="__main__")'
```

Coverage includes temporary tmpfiles, session/activity protection, three-state administrator installation, same-origin Web, denial freezing, strict merge, SHA deployment, real linked-worktree migration/rollback, conflicts/recovery, quarantine/restore, and Runtimes. Tests never clean real data, invoke paid models, or publish. Protected host `.claude` temporary paths remain protected; create `/tmp` fixtures rather than weakening rules.

See [THIRD_PARTY.md](../THIRD_PARTY.md) for upstream versions, licenses, and patches. Installation does not automatically commit, push, publish to GitHub, or enable a marketplace.
