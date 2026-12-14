# Console deployment and operations

MachinePilot manages host resources as a local maintenance workspace. Listen only on loopback and preserve native permissions, resource previews/execution grants, bubblewrap isolation, and one scheduling owner for each existing business timer.

| Environment | Recommended path | Constraint |
| --- | --- | --- |
| Linux desktop | Source/wheel installation → `mach console install` | Switch only the Web unit, not business timers |
| Headless SSH | Same installation, reached through SSH -L | No public management reverse proxy; lingering is explicitly enabled |
| No systemd / WSL / CI | `mach --home /absolute/fixture serve --port 18787 --no-scheduler` | Foreground ownership with isolated data; namespaces must work |
| Multiple instances | Foreground processes with distinct `--home` and `--port` | One persistent host console is supported; test instances must not adopt its unit |

## Install and inspect first

Requires Linux, Python 3.12+, bubblewrap, and permitted unprivileged namespaces. Production frontend assets ship with the wheel/source; runtime needs no Node. For a source installation:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[platform]'
# Inspect an isolated home first, without enabling business resources.
.venv/bin/mach --home "$PWD/.work/demo" serve --port 18787 --no-scheduler
# Another terminal:
.venv/bin/mach --home "$PWD/.work/demo" console doctor --port 18787
```

Open `http://127.0.0.1:18787/`. Settings → Deployment and diagnostics shows running/installed versions, paths, service state, unverified namespace capability, and maintenance commands. Doctor checks the environment and actual HTTP instance identity. Finding bwrap does not establish usable namespaces; verify isolation as described in the README without weakening the sandbox.

To adopt the host Web console, finish in-flight platform tasks and run `mach console install --port 8787`. Existing `deployment.py` is the sole unit producer: it verifies owned units, saves the old entry point, and requires a real HTTP check before success. Failure restores the original entry point. External or drifted units are not overwritten. Isolated `--home` explicitly refuses real user-unit installation; keep this protection. Native execution failure never automatically selects root/system units.

## SSH and systems without a user manager

```sh
# Run locally, using ports reported by console doctor.
ssh -N -L 18787:127.0.0.1:8787 user@server
# Open http://127.0.0.1:18787/ in the local browser.
```

For operation without an active login, explicitly run `loginctl enable-linger "$USER"`. Administrator permission may be required; no automatic sudo. Service PATH differs from an interactive shell. The existing unit pins known tool directories; resolve other missing tools through supported installation/PATH changes, not unlimited environment inheritance or permissions.

Without systemd, let the terminal or an existing supervisor own `serve`; SIGTERM initiates graceful shutdown. Multiple instances need separate homes and ports. Never run two scheduling owners against one state directory. CI uses temporary home and `--no-scheduler`, without host resources. Docker is not recommended by default: containers do not see the complete host, and arbitrary HOME/Docker-socket mounts or privileged execution change security boundaries rather than providing equivalent deployment.

## Upgrade, rollback, and uninstall

1. Finish in-flight tasks. Retain the current version/source revision and make offline backups of configuration, SQLite state including WAL, and deliverable directories. Copying a running database's main file alone is not a complete backup.
2. Stop the affected Web/daemon, not business timers such as Clean/Git as a side effect of source upgrades.
3. Fast-forward a clean source tree and reinstall through the original venv; replace wheels with trusted builds; keep the original source for uv tool installs. Frontend changes require regenerated release assets, not React source alone.
4. Restart only `mach-clean-web.service`, then inspect doctor and Settings. Equal package versions do not prove reinstalled code was loaded.
5. Revert code with the retained wheel/commit; database downgrades are not automatic. To restore pre-adoption Web, use `mach console rollback`. It checks saved unit/configuration drift and in-flight tasks before restoring the original entry point, without touching business timers.

Uninstall in separate stages: undo this owned Web switch with console rollback, then remove the program through its original installation method. Rollback may restore an older Clean Web still using the interpreter, so **inspect dependencies before deleting it**. Preserve configuration, resources, SQLite, quarantine directories, and user deliverables. Retiring existing business engines is a separate explicit operation, never an opportunity to delete timers or data incidentally.

| Failure | Next step |
| --- | --- |
| Doctor HTTP failure or directory mismatch | Inspect port and home; do not stop unknown processes |
| Missing bwrap or denied namespaces | Install/restore supported isolation; never disable the sandbox |
| systemd --user unavailable | Use foreground serve and inspect the user bus; no automatic sudo |
| Console already installed | Use the existing service or explicitly roll back; do not overwrite recovery points |
| Unit/configuration drift | Reconcile user changes without forced overwrite |

[Orchestra](https://github.com/zhouguuyuan/orchestra), [SeatMux](https://github.com/zhouguuyuan/SeatMux), and [PraxisMesh](https://github.com/zhouguuyuan/praxis-mesh) are optional integrations, not a mandatory always-running host-maintenance suite.

References: [systemd.service](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html) for ExecStart escaping and [systemd/User](https://wiki.archlinux.org/title/Systemd/User) for user services and lingering. Deployment extends the existing producer without a parallel framework.
