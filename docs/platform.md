# Platform guide and extension SDK

[Project overview](../README.md) · [Established engines and migration](legacy.md) · [Contributing](../CONTRIBUTING.md)

## Installation and troubleshooting

Start with the [README quick start](../README.md#quick-start), a dedicated virtual environment, and isolated `--home`. Migration, systemd installation, and models are not prerequisites. Register `examples/resources/host-health.yaml` directly. CLI and Web must use the same `--home` to share resources.

| Symptom | Next step |
| --- | --- |
| `mach` is missing | Use `.venv/bin/mach` after source installation, or activate the dedicated environment; never sudo pip |
| UI opens but a resource cannot run | Plugin and resource enablement are separate. Inspect activity, missing commands, and sandbox errors; Web availability is not execution acceptance |
| `bwrap` is missing | Install the distribution's bubblewrap package, such as `sudo apt install bubblewrap` on Debian/Ubuntu, with explicit user confirmation |
| Namespace creation is denied | Use an environment supporting unprivileged bwrap and inspect distribution/AppArmor/container restrictions; do not disable security or fall back to unsandboxed execution |
| Port is occupied | Choose an unused loopback port and open that port; do not stop unrelated services |
| Resource already exists | Check `--home`; do not repeat create. Edit through save with its revision |
| Preview is stale | Configuration, plugin/Runtime, or object identity changed; preview again before explicit execution |
| No model or no paid usage wanted | Read-only health and deterministic rules need no model. Never enter fake credentials to pass Runtime validation |

Only after deciding to adopt Web in the default user layout, run:

```bash
mach console install
mach console status
mach console rollback
```

This is explicit deployment, not an isolated demo. It manages only the Web unit and deployment rollback point, without enabling new business timers. See [established engines](legacy.md) for existing deployments and Clean/Git recovery semantics. Never install real user services from isolated test configuration.

## Run a read-only path

After installing the `platform` extras, save `host.yaml`:

```yaml
id: host
name: Host health
plugin: smart-health
enabled: false
policy:
  consecutive_samples: 3
permissions: {}
schedule:
  owner: manual
  trigger: manual
runtimes: {}
```

```bash
mach plugin enable smart-health
mach resource create --file host.yaml
mach resource discover host
mach resource enable host
mach plan host
mach run host --apply
mach task show RUN_ID
```

The four-step Web wizard can register the same resource. In a run record, `sample.producer=host-psutil` means read-only host sampling supplied data to the isolated worker. PID/network namespace views never claim to represent host processes or ports. Without SMART permission, the result is unavailable, not a fabricated zero.

YAML is the resource configuration source of truth. Save existing resources with `mach resource save --file host.yaml --revision N`; Web saves include the revision read earlier. `runtimes` maps phases to configured Runtime names, not model names.

## Eight plugins: permissions and recovery

| Plugin | Main path | Boundaries |
| --- | --- | --- |
| SmartClean | Temporary files → bounded preview → trash/archive → undo by original run | Trash requires trash; archive requires archive+write; undo requires restore. New directories remain withheld until explicit approval and a new preview. Same-filesystem moves do not reclaim space. Existing permanent cleanup retains its systemd helper |
| SmartGit | Registered repository → read-only diff → selected Runtime review → skip unchanged input | Review requires read_content+ai, plus network for online Runtimes. Linked worktrees separately authorize the main `.git` through read_paths. Write maintenance uses established domain policies and unified `git:owner/repo` resources, preserving permission, freeze, validation, and SHA gates. New YAML maintain delegation is not implemented: preview is blocked rather than ignoring the selected Runtime or duplicating policies |
| SmartBackup | Init → backup → check → snapshots → restore to a new directory | Explicit repository and existing destination parents; password_env is only a credential reference. Source read and destination write permissions are separate. SQLite uses online backup; DuckDB requires a consistency contract. Retain/prune need separate permanent-deletion permission |
| SmartHealth | Host samples → sustained thresholds/EWMA → metric history | Normal operation makes no model calls. Diagnosis requires ai/network, diagnose, and an operate Runtime. Attempt a continuing anomaly only once; recurrence after recovery may trigger again. Diagnosis failure does not block collection or authorize process termination |
| SmartService | Registered user unit or existing rootless Compose service → desired state → restricted recovery | Recovery requires service_restart, cooldown, and attempt budgets. Unknown units are not created. Compose can start/stop/restart existing containers only, never up/build/exec. Workers receive no Docker/D-Bus socket |
| SmartOrganizer | Bounded metadata rules → optional unknown-file classification → root-local no-replace moves → undo | Write permission required; undo also requires restore. Models propose in-root moves only; content requires read_content separately. Conflicts or identity changes stay in place. No cross-filesystem copy-and-delete |
| SmartDependency | Read-only inventory → independent uv/pip/npm candidate environment → registered validation → manifest/lock write-back → undo | Project updates require read_content+dependency_update; online resolution also requires network. Never replace production venvs or default to system-package updates. Without an installer contract, apt/unknown CLIs remain read-only or blocked, never falsely upgraded |
| SmartWorkspace | Bounded project/venv/worktree/host-port association → receiving resources | Age proves neither inactivity nor completion. New Git/Clean/Backup resources are disabled and inherit no permissions. Agent-state contents require separate read_content and read paths |

Plugin JSON Schema is authoritative; inspect it through the plugin page or `mach plugin schema smart-backup`. Never put permissions, shell strings, or credentials inside policy fields.

### Backup example: explicitly authorize destinations first

```yaml
id: project-backup
name: Project backup
plugin: smart-backup
path: /absolute/project
enabled: false
policy:
  repository: /absolute/backup-parent/repository
  password_env: MACH_BACKUP_PASSWORD
  database_mode: sqlite-online
  restore_directory: /absolute/restore-parent/new-restored-directory
permissions:
  backup: true
  restore: true
  read_paths: [/absolute/backup-parent]
  write_paths: [/absolute/backup-parent, /absolute/restore-parent]
```

`write_paths` selects existing exact parent directories; the restore directory itself must not exist. Initialize with `mach plan project-backup --action init` and `mach run project-backup --action init --apply`, then use the default operate action. Restore may select a recorded snapshot's unique hexadecimal prefix through `snapshot_id`. Passwords come from the host environment, not configuration, argv, or Web responses. Real remote credentials, network access, and consistency require separate verification; passing a local fixture is not cloud acceptance.

### Narrow Compose interface

Policy requires `backend=compose`, `compose_file`, `compose_project`, `service`, and `docker_host=unix:///run/user/UID/docker.sock`. The file must be within authorized paths with read_content permission. The socket belongs to the current user, and daemon SecurityOptions must establish rootless operation. Existing container project/service/config_files labels must match registration exactly.

The host queries identity and labels with an empty Docker config and explicit host, rechecks before recovery, then operates only on those complete container IDs. It does not resolve Compose include/env_file, pull images, deploy containers, or accept rootful/TCP sockets. Protocol fixtures do not prove rootless Docker is installed or running; missing dependencies fail explicitly.

## Scheduling, cancellation, and versions

`schedule.owner` is manual, daemon, or systemd. Daemon triggers support intervals, five-field cron with timezone, debounced files, and anomalies whose event_source names a Health resource. Manual resources create no internal timer; systemd-owned resources bypass APScheduler. Existing Clean/Git engines retain their periods and budgets; unified pages display and request their original entry points.

`mach daemon` and `mach serve` start the same application service with Scheduler by default. `--no-scheduler` is suitable for temporary Web access. The state store owns singleton execution, input deduplication, path leases, and queues. Pending work can recover; running work with a dead executor becomes unknown, without replay. Safe pre-submission preflight failures may be attempted at most three times on later triggers. Once submission begins, unconfirmed outcomes block automatic replay. Scheduler state retains the cause, attempts, and need for explicit correction.

Another process can submit `mach task cancel RUN_ID`; the executor reads the shared queue cancellation bit. Transient workers stop with their owning daemon; process groups and bwrap clean up children. Cancellation is not undo. Restore moves through the original run's recovery interface; systemd or remote actions already submitted remain subject to domain outcomes.

Previews and queued tasks bind resource revision, plugin directory/manifest, selected Runtime/provider, and Runtime-extension version. Changes require a new preview. Extensions referenced by queued/running work cannot be disabled, upgraded, uninstalled, or rolled back. Version directories remain; uninstall preserves resources/history. `mach plugin restore EXTENSION_ID` restores only a retained version's installation record and leaves it disabled.

## Harnesses and model providers

Save a complete configuration, replacing model placeholders with models actually available to you:

```json
{
  "providers": {
    "local": {"kind":"ollama","base_url":"http://127.0.0.1:11434","model":"YOUR_INSTALLED_LOCAL_MODEL"}
  },
  "runtimes": {
    "local_agent": {"kind":"microagent","provider":"local","max_turns":8,"timeout_seconds":120},
    "review_codex": {"kind":"codex","model":"YOUR_AUTHORIZED_MODEL"}
  }
}
```

Use `mach console set-runtimes --file runtimes.json` or save on the Runtime page. Secrets use only `api_key_env`/`env_refs` references. Saving invokes no model. `mach console probe-provider NAME` or **Read model list** requests only the SDK list endpoint, or local Ollama tags, never generation. List success proves neither inference, balance, nor model access; list failure does not prove a compatible service cannot infer. Unknown authentication and cost stay unknown.

MicroAgent supports bounded multi-turn execution with six read-only tools: list_directory, stat_file, read_file, search_files, get_resource_state, and get_policy. The host checks paths, content permission, symlinks, credentials, input/output bytes, tokens, and turns. There is no arbitrary shell.

Claude CLI uses no-tools/strict MCP/safe-mode/dontAsk and verifies success and permission_denials. Codex uses exec JSONL/read-only/ephemeral. OpenCode uses run JSON with every tool denied. External uses one JSON stdin/stdout exchange. The latter three have no shared native max_turns mechanism; the interface reports their limits. Only MicroAgent currently consumes platform provider mappings. Top-level provider configuration for CLI/External is rejected at save, preventing silent use of a default service. CLIs use their own authentication and an explicit model; External receives the request model, while Runtime extensions use config endpoint/model/credential references. Missing commands, incompatible protocols, and authentication failures block without permission expansion or provider switching. CLI Harnesses see only supplied context, not managed-resource mounts; use MicroAgent for controlled file tools. Real generation consumes quota and requires separate authorization.

### Network and proxies

Some network adapters currently use the local `127.0.0.1:7890` proxy convention, including project dependency updates and some external MicroAgent provider paths. This is not a default available on every Linux host. The platform neither installs nor starts a proxy; do not enable dependent online tasks without it. Read-only health is offline; local-provider loopback connections are direct. External CLIs use their own network configuration. Remote execution hosts cannot treat a local computer's loopback proxy as a reachable remote service. General configurable proxy support is not implemented across all adapters; setting one environment variable is not proof of platform-wide coverage.

## Three extension types

An extension directory contains `plugin.toml`, `policy.schema.json`, and `plugin.py`; policy packs contain data only. Installation reads manifests/schemas without importing extensions or executing setup/npm scripts. Symlinks, parent traversal, and oversized packages are refused. Remote installation accepts GitHub HTTPS with a fixed ref, records the actual commit, and leaves installs/upgrades disabled.

```toml
[plugin]
id = "smart-directory-count"
name = "Directory count"
version = "1.0.0"
api_version = 1
type = "management-plugin"
entrypoint = "plugin.py"
permissions = []
```

Bundled examples:

```bash
mach plugin install bundled:plugins/directory-count
mach plugin enable smart-directory-count
mach plugin install bundled:policy-packs/host-health
mach plugin install bundled:runtimes/openai-json --grant network
mach plugin rollback EXTENSION_ID
mach plugin uninstall EXTENSION_ID
mach plugin restore EXTENSION_ID
```

- **management-plugin:** stdin `{resource, operation, run_id, state_dir, ...}`, with discover/plan/execute/undo operations. stdout returns `{ok:true,result:...}` or `{ok:false,error:"Actionable explanation"}`. Plan returns ActionPlan fields resource_id/plugin/action/configuration/snapshot/actions/required_permissions/status. Execute returns ExecutionResult fields status/message/data/undo_available. Entry points run in independent bwrap and cannot assume HOME, network, or writable source directories.
- **runtime-provider:** Runtime configuration uses `kind=external, extension=EXTENSION_ID, config={...}`. Manifest permissions require both installation grants and resource permissions. stdin is AgentRequest (task/context/output_schema/budgets); stdout is `{status:"success",output:{...},model,usage,cost_usd}`. An independent sandbox mounts only the selected entry point and dependencies, not resource directories or platform-global configuration. The example uses one official OpenAI SDK turn with explicit endpoint/model/credential references, never automatic paid-model selection.
- **policy-pack:** the `pack.json` resources array produces disabled proposals only. No permissions, credentials, scripts, private absolute paths, or implicit enablement. Web requires review before registration, and receiving plugins revalidate their own schemas. Partial registration preserves successful entries and reports partial, not fabricated atomic completion.

Examples ship under `machinepilot/marketplace/examples/`. `marketplace/index.json` is a local index, not an existing public registry. Publication, billing, and automatic trust of external indexes are outside default authorization.

## Build and verification

Frontend: run `npm --prefix frontend ci`, then `npm --prefix frontend run build`. Production does not need Node. Python wheels include static JS/CSS, eight plugin manifests/schemas, example extensions, and upstream NOTICE files.

Run tests in batches of no more than three files. Clean fixtures belong in newly created `/tmp` basetemp directories, never under protected ancestors such as `.claude` or production projects. Do not weaken production protections for tests. Real-model, cloud-backup, production-service, and system-upgrade acceptance needs separate authorization; fake HTTP/CLI tests establish only protocol and permission behavior.
