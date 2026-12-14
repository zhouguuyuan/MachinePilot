"""One-time migration and rollback: stop scheduling before moving state; never trigger business cleanup, models, or publication."""
import argparse
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from .config import ConfigError, atomic_json, read_json
from .layout import Layout, launch_argv, plugin_environment
from .process import run_process
from .store import write_lock

OLD_UNITS = ("t-c-cleanup.timer", "t-c-cleanup.service", "t-c-web.service", "t-c-deploy.service", "t-c-activity.service",
             "t-c-crypto-coop.service", "t-c-crypto-coop-preview.service", "t-c-crypto-maintenance.service", "t-c-crypto-maintenance-preview.service",
             "git-steward.timer", "git-steward.service")


def quote(value):
    return json.dumps(str(value).replace("%", "%%"), ensure_ascii=False)


def command_line(args):
    return " ".join(quote(arg).replace("$", "$$") for arg in args)


def setup_runtime(layout, python):
    python = Path(python).expanduser().absolute()
    version = run_process([str(python), "-I", "-c", "import sys; print('.'.join(map(str,sys.version_info[:2])))"])
    if version["returncode"] or version["stdout"].strip() != "3.15":
        raise ConfigError("An explicitly selected existing Python 3.15 interpreter is required; system Python is never downloaded or upgraded automatically")
    target = layout.git_python.parent.parent
    if target.exists():
        if not layout.git_python.is_file():
            raise ConfigError("Git runtime directory exists but is incomplete; preserving it unchanged")
        actual = run_process([str(layout.git_python), "-I", "-c", "import sys;print('.'.join(map(str,sys.version_info[:2])))"])
        if actual["returncode"] or actual["stdout"].strip() != "3.15":
            raise ConfigError("Existing platform runtime version does not match")
        return {"status": "success", "python": str(layout.git_python), "created": False}
    result = run_process(["uv", "venv", "--offline", "--python", str(python), str(target)], timeout=60)
    if result["returncode"]:
        raise RuntimeError("Independent runtime creation failed; no fallback to the legacy T-G venv")
    return {"status": "success", "python": str(layout.git_python), "created": True}


class Migrator:
    def __init__(self, layout, tc_root, tg_root, *, user_root=None, runner=run_process):
        self.layout = layout
        self.tc_root = Path(tc_root).absolute()
        self.tg_root = Path(tg_root).absolute()
        self.user_root = Path(user_root or Path.home()).absolute()
        self.units = self.user_root / ".config/systemd/user"
        self.bins = self.user_root / ".local/bin"
        self.runner = runner

    def systemctl(self, *args, check=True):
        result = self.runner(["/usr/bin/systemctl", "--user", *args], timeout=40)
        if check and result["returncode"]:
            raise RuntimeError(f"systemctl {args[0]} failed: {result['stdout'][-2000:]} {result['stderr'][-2000:]}")
        return result

    def properties(self, name):
        result = self.systemctl("show", name, "--property=ActiveState,UnitFileState,SubState", check=False)
        if result["returncode"]:
            raise RuntimeError("Cannot read the user service manager; service state will not be guessed")
        return dict(line.split("=", 1) for line in result["stdout"].splitlines() if "=" in line)

    def moves(self):
        return [(self.tc_root / "config/registry.local.json", self.layout.clean_config),
                (self.tc_root / "state", self.layout.clean_state),
                (self.user_root / ".config/git-steward", self.layout.git_config),
                (self.user_root / ".local/state/git-steward", self.layout.git_state)]

    def preview(self):
        if self.layout.migration.exists():
            record = read_json(self.layout.migration)
            if record["status"] != "rolled_back":
                return {"status": record["status"], "record": str(self.layout.migration), "next_action": "status or rollback; do not repeat migration"}
        for source, target in self.moves():
            if not source.exists() or source.is_symlink():
                raise ConfigError(f"Source is missing or is a symlink: {source}")
            if target.exists() or target.is_symlink():
                raise ConfigError(f"Target already exists; overwrite refused: {target}")
        clean = read_json(self.moves()[0][0])
        git = read_json(self.moves()[2][0] / "policy.json")
        if clean.get("version") != 1 or not isinstance(clean.get("policies"), list) or not isinstance(git.get("repositories"), list):
            raise ConfigError("Unsupported source registry format")
        for name in ("mach", "t-c", "git-steward"):
            path = self.bins / name
            if not path.exists() and not path.is_symlink():
                continue
            expected = self.tc_root / "tc.py" if name == "t-c" else self.tg_root / "integration/git-steward"
            if not path.is_symlink() or path.resolve() != expected.resolve() or name == "mach":
                raise ConfigError(f"A different command entry point exists; overwrite refused: {path}")
        names = [name for name in OLD_UNITS if (self.units / name).is_file()]
        for name in names:
            target = self.units / name
            if target.is_symlink():
                raise ConfigError(f"Original unit is a symlink; verify ownership first: {target}")
            self.properties(name)
        return {"status": "ready", "clean_policies": len(clean["policies"]), "git_repositories": len(git["repositories"]),
                "moves": [{"source": str(a), "target": str(b)} for a, b in self.moves()], "old_units": names,
                "side_effects": "Only apply pauses old scheduling, migrates state, and restores equivalent new scheduling; it does not trigger business tasks"}

    def _save(self, record):
        atomic_json(self.layout.migration, record)

    @contextlib.contextmanager
    def _source_locks(self, paths=None):
        descriptors = []
        try:
            for path in (paths if paths is not None else (self.tc_root / "state/run.lock", self.user_root / ".local/state/git-steward/local-run.lock")):
                fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                descriptors.append(fd)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise RuntimeError("A legacy task still holds the lock; do not steal it or terminate business operations") from error
            yield
        finally:
            for fd in descriptors:
                os.close(fd)

    def _repair(self, old_state, new_state):
        repaired = []
        for base in (new_state / "clones", new_state / "publish/clones"):
            if not base.exists():
                continue
            # Baton uses exclusive owner/repo clones; inspect bounded depth only, never traverse object stores.
            stack = [(base, 0)]
            visited = 0
            while stack:
                path, depth = stack.pop()
                visited += 1
                if visited > 1000:
                    raise RuntimeError("Managed clone layout exceeds the migration budget")
                if (path / ".git").is_dir() and not (path / ".git").is_symlink():
                    targets = []
                    admin = path / ".git/worktrees"
                    if admin.is_dir():
                        for work in admin.iterdir():
                            pointer = work / "gitdir"
                            if not pointer.is_file():
                                continue
                            original = Path(pointer.read_text().strip())
                            if original.is_relative_to(old_state):
                                target = new_state / original.relative_to(old_state)
                            elif original.is_relative_to(new_state):
                                target = original
                            else:
                                raise RuntimeError("Worktree points outside managed state; no speculative repair")
                            if not target.is_file():
                                raise RuntimeError(f"Worktree pointer target is missing; preserve the task: {target}")
                            targets.append(str(target.parent))
                    result = self.runner(["git", "-c", "core.fsmonitor=false", "-C", str(path), "worktree", "repair", *targets], timeout=30)
                    if result["returncode"]:
                        raise RuntimeError("Managed worktree repair failed; switching cannot continue")
                    for target in targets:
                        check = self.runner(["git", "-c", "core.fsmonitor=false", "-C", target, "rev-parse", "--show-toplevel"], timeout=10)
                        if check["returncode"] or Path(check["stdout"].strip()).resolve() != Path(target).resolve():
                            raise RuntimeError("Migrated worktree cannot be opened")
                    repaired.append(str(path))
                    continue
                if depth < 3:
                    stack.extend((item, depth + 1) for item in path.iterdir() if item.is_dir() and not item.is_symlink())
        return repaired

    def _relocate_drafts(self, source_root, target_root, state_root):
        # Update only consumed structured path fields, never historical bodies, logs, or publication idempotency markers.
        repos = state_root / "repos"
        if not repos.exists():
            return
        for name in ("remote-scan.json", "local-scan.json"):
            for path in repos.glob("*/*/" + name):
                data = read_json(path)
                if not data.get("draft"):
                    continue
                draft = Path(data["draft"])
                if draft.is_relative_to(source_root):
                    data["draft"] = str(target_root / draft.relative_to(source_root))
                    atomic_json(path, data)
                elif not draft.is_relative_to(target_root):
                    raise RuntimeError(f"Active draft references a path outside managed state; no speculative rewrite: {path}")

    def _new_units(self, record):
        from .plugin_cli import PLUGIN_ROOT
        sys.path.insert(0, str(PLUGIN_ROOT / "smart_clean/src"))
        from tc import config, deploy
        config.CONFIG, config.STATE = self.layout.clean_config, self.layout.clean_state
        generated = deploy.units(read_json(config.CONFIG))
        for name, saved in record["old_units"].items():
            if name.startswith("t-c-crypto-"):
                generated[name.replace("t-c-", "mach-clean-", 1)] = saved["content"].replace("# Managed by T-C", "# Managed by MachinePilot Clean")
        original = record["old_units"]["git-steward.service"]["content"]
        replacements = {
            # WorkingDirectory is not a shell argument list; systemd treats quotes as path characters.
            "WorkingDirectory": str(PLUGIN_ROOT / "smart_git").replace("%", "%%"),
            "ExecStartPre": command_line(launch_argv("git", "init", python=self.layout.git_python)),
            "ExecStart": command_line(launch_argv("git", "run", python=self.layout.git_python)),
            "ReadWritePaths": " ".join(quote(path) for path in (self.layout.git_config, self.layout.git_state, Path.home() / ".claude")),
        }
        for key, value in replacements.items():
            if len(re.findall(r"(?m)^" + key + "=", original)) != 1:
                raise RuntimeError(f"Original Git service field {key} is not a single fixed value; speculative rewrite refused")
            original = re.sub(r"(?m)^" + key + r"=.*$", lambda _: key + "=" + value, original)
        generated["mach-git.service"] = "# Managed by MachinePilot Git\n" + original
        generated["mach-git.timer"] = "# Managed by MachinePilot Git\n" + record["old_units"]["git-steward.timer"]["content"].replace("git-steward.service", "mach-git.service")
        return generated

    def _refresh_git(self):
        env = plugin_environment(self.layout.paths.home)
        result = self.runner(launch_argv("git", "config-refresh", python=self.layout.git_python), env=env, timeout=60)
        if result["returncode"]:
            raise RuntimeError("New Git configuration generation failed; do not call init to recreate authorization")
        result = self.runner(launch_argv("git", "run", "--dry-run", python=self.layout.git_python), env=env, timeout=60)
        if result["returncode"]:
            raise RuntimeError("New Git configuration failed actual dry-run consumption")

    def _bin_snapshot(self, name):
        path = self.bins / name
        if path.is_symlink():
            return {"kind": "symlink", "value": os.readlink(path)}
        if path.exists():
            return {"kind": "file", "value": path.read_text(), "mode": path.stat().st_mode & 0o777}
        return {"kind": "absent"}

    def apply(self):
        ready = self.preview()
        if ready["status"] != "ready":
            if ready["status"] == "completed":
                return {"status": "success", "already_migrated": True, "record": str(self.layout.migration)}
            raise ConfigError("An unfinished migration exists; inspect status/rollback before retrying, without replaying apply")
        if not self.layout.git_python.is_file():
            raise ConfigError("Run mach migrate runtime first to create an independent Python 3.15 runtime")
        if self.layout.migration.exists():
            previous = read_json(self.layout.migration)
            atomic_json(self.layout.migration.with_name(f"migration-rolled-back-{time.time_ns()}.json"), previous)
        record = {"version": 1, "status": "preparing", "at": time.time(), "old_units": {}, "moves": [], "created_units": [], "unit_contents": {},
                  "bin_entries": {name: self._bin_snapshot(name) for name in ("mach", "t-c", "git-steward")},
                  "user_root": str(self.user_root), "tc_root": str(self.tc_root), "tg_root": str(self.tg_root), "state_backups": {}}
        for name in ready["old_units"]:
            record["old_units"][name] = {"content": (self.units / name).read_text(), **self.properties(name)}
        for needed in ("git-steward.service", "git-steward.timer", "t-c-cleanup.timer", "t-c-web.service"):
            if needed not in record["old_units"]:
                raise ConfigError(f"Automatic migration requires a complete existing deployment; missing {needed}")
        self._save(record)
        try:
            for name in ("t-c-cleanup.timer", "git-steward.timer"):
                self.systemctl("disable", "--now", name)
            self.systemctl("stop", "t-c-web.service")
            # Never force-kill active business work; stop new dispatch and wait within bounds for the current oneshot to exit.
            for name in ("t-c-cleanup.service", "git-steward.service"):
                if self.properties(name).get("ActiveState") in {"active", "activating", "deactivating"}:
                    raise RuntimeError(f"{name} is still running; migration stopped new dispatch. Wait for natural completion before rollback/retry; do not terminate business work")
            with self._source_locks():
                record["status"] = "moving"
                self._save(record)
                for source, target in self.moves():
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    if source.stat().st_dev != target.parent.stat().st_dev:
                        raise RuntimeError("State spans filesystems; unverified copy-and-switch refused")
                    record["moves"].append({"source": str(source), "target": str(target)})
                    self._save(record)
                    os.rename(source, target)
                record["repaired_clones"] = self._repair(self.user_root / ".local/state/git-steward", self.layout.git_state)
                self._relocate_drafts(self.user_root / ".local/state/git-steward", self.layout.git_state, self.layout.git_state)
                for filename in ("deployment-rollback.json", "migration.json"):
                    path = self.layout.clean_state / filename
                    if path.is_file():
                        old = read_json(path)
                        record["state_backups"][filename] = old
                        # These are active deployment-control state, not historical logs; change only known unit keys and service values.
                        changed = json.loads(json.dumps(old).replace("t-c-", "mach-clean-"))
                        if filename == "migration.json":
                            changed["owner"] = "MachinePilot Clean"
                        atomic_json(path, changed)
                files = [self.layout.git_config / name for name in ("baton.toml", "publish-baton.toml")]
                files += list((self.layout.git_config / "verify").glob("*.sh"))
                record["generated_backups"] = {str(path.relative_to(self.layout.git_config)): {"text": path.read_text(), "mode": path.stat().st_mode & 0o777} for path in files if path.is_file()}
                self._save(record)
                self._refresh_git()
                generated = self._new_units(record)
                stage = self.layout.paths.state / "migration-unit-stage"
                stage.mkdir(parents=True, exist_ok=True, mode=0o700)
                for name, content in generated.items():
                    if (self.units / name).exists() or (self.units / name).is_symlink():
                        raise ConfigError(f"Target unit exists; no overwrite: {name}")
                    (stage / name).write_text(content)
                names = list(generated)
                for index in range(0, len(names), 3):
                    result = self.runner(["/usr/bin/systemd-analyze", "--user", "verify", *[str(stage / name) for name in names[index:index+3]]], timeout=40)
                    if result["returncode"]:
                        raise RuntimeError("New unit syntax validation failed: " + result["stderr"][-3000:])
                for name, content in generated.items():
                    with (self.units / name).open("x") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    record["created_units"].append(name)
                    record["unit_contents"][name] = content
                    self._save(record)
                self._install_commands(record)
                self._copy_timer_stamp(record)
                record["status"] = "installed"
                self._save(record)
            self.systemctl("daemon-reload")
            if record["old_units"]["t-c-web.service"].get("UnitFileState") in {"enabled", "enabled-runtime"}:
                self.systemctl("enable", "--now", "mach-clean-web.service")
                self._web_health()
            for before, after in (("t-c-cleanup.timer", "mach-clean-cleanup.timer"), ("git-steward.timer", "mach-git.timer")):
                if record["old_units"][before].get("UnitFileState") in {"enabled", "enabled-runtime"}:
                    self.systemctl("enable", "--now", after)
            record["status"] = "completed"
            record["finished"] = time.time()
            self._save(record)
            return {"status": "success", "record": str(self.layout.migration), "clean_policies": ready["clean_policies"],
                    "git_repositories": ready["git_repositories"], "business_run_executed": False}
        except BaseException as error:
            record["error"] = str(error)
            self._save(record)
            try:
                self.rollback()
            except BaseException as rollback_error:
                record["status"] = "rollback_failed"
                record["rollback_error"] = str(rollback_error)
                self._save(record)
            raise

    def _install_commands(self, record):
        self.bins.mkdir(parents=True, exist_ok=True)
        launcher = shlex.join(launch_argv())
        bodies = {"mach": "#!/usr/bin/env bash\n# Managed by MachinePilot\nexec " + launcher + ' "$@"\n',
                  "t-c": '#!/usr/bin/env bash\n# Managed by MachinePilot compatibility\nexec ' + shlex.quote(str(self.bins / "mach")) + ' clean "$@"\n',
                  "git-steward": '#!/usr/bin/env bash\n# Managed by MachinePilot compatibility\nexec ' + shlex.quote(str(self.bins / "mach")) + ' git "$@"\n'}
        for name, content in bodies.items():
            path = self.bins / name
            temporary = path.with_name(path.name + ".mach-new")
            with temporary.open("x") as stream:
                stream.write(content)
            temporary.chmod(0o755)
            os.replace(temporary, path)
            record.setdefault("installed_commands", {})[name] = content
            self._save(record)

    def _copy_timer_stamp(self, record):
        directory = self.user_root / ".local/share/systemd/timers"
        old = directory / "stamp-git-steward.timer"
        new = directory / "stamp-mach-git.timer"
        if new.exists():
            raise ConfigError("Target Git timer timestamp exists; no overwrite")
        if old.exists():
            record["created_stamp"] = str(new)
            self._save(record)
            shutil.copy2(old, new)

    def _web_health(self):
        port = read_json(self.layout.clean_config).get("port", 8787)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        last = None
        for _ in range(10):
            try:
                with opener.open(f"http://127.0.0.1:{port}/", timeout=2) as response:
                    if response.status == 200:
                        return
            except OSError as error:
                last = error
                time.sleep(0.1)
        raise RuntimeError(f"New cleanup UI is not ready: {last}")

    def rollback(self):
        record = read_json(self.layout.migration)
        paths = [path for path in (self.layout.clean_state / "run.lock", self.layout.git_state / "local-run.lock") if path.parent.exists()]
        with self._source_locks(paths):
            return self._rollback(record)

    def _rollback(self, record):
        if record["status"] == "rolled_back":
            return {"status": "success", "already_rolled_back": True}
        for name in record["created_units"]:
            if name.endswith(".timer") or name == "mach-clean-web.service":
                self.systemctl("disable", "--now", name, check=False)
        for name in ("mach-clean-cleanup.service", "mach-git.service"):
            if name in record["created_units"] and self.properties(name).get("ActiveState") in {"active", "activating", "deactivating"}:
                raise RuntimeError("New business tasks are still running; do not interrupt automatically. Wait before rollback")
        for name in record["created_units"]:
            target = self.units / name
            if target.is_symlink() or (target.exists() and target.read_text() != record["unit_contents"][name]):
                raise RuntimeError("Unit ownership or content changed; rollback will not overwrite it")
        for name, expected in record.get("installed_commands", {}).items():
            path = self.bins / name
            if path.is_symlink() or (path.exists() and path.read_text() != expected):
                raise RuntimeError("Command entry-point ownership changed; no overwrite")
        for filename, value in record["state_backups"].items():
            path = self.layout.clean_state / filename
            if path.parent.exists():
                atomic_json(path, value)
        for relative, saved in record.get("generated_backups", {}).items():
            path = self.layout.git_config / relative
            if path.parent.exists():
                path.write_text(saved["text"])
                path.chmod(saved["mode"])
        if self.layout.git_state.exists():
            self._relocate_drafts(self.layout.git_state, self.user_root / ".local/state/git-steward", self.layout.git_state)
        for move in reversed(record["moves"]):
            source, target = Path(move["source"]), Path(move["target"])
            if source.exists() and target.exists():
                raise RuntimeError("Rollback source and target both exist; overwrite refused")
            if target.exists():
                os.rename(target, source)
        old_git = self.user_root / ".local/state/git-steward"
        if old_git.exists():
            self._repair(self.layout.git_state, old_git)
        for name in record["created_units"]:
            target = self.units / name
            if target.exists():
                target.unlink()
        for name in record.get("installed_commands", {}):
            saved = record["bin_entries"][name]
            path = self.bins / name
            if path.exists() or path.is_symlink():
                path.unlink()
            if saved["kind"] == "symlink":
                path.symlink_to(saved["value"])
            elif saved["kind"] == "file":
                path.write_text(saved["value"])
                path.chmod(saved["mode"])
        if record.get("created_stamp"):
            Path(record["created_stamp"]).unlink(missing_ok=True)
        self.systemctl("daemon-reload")
        for name, saved in record["old_units"].items():
            if saved.get("UnitFileState") in {"enabled", "enabled-runtime"} and (name.endswith(".timer") or name == "t-c-web.service"):
                self.systemctl("enable", "--now", name)
        record["status"] = "rolled_back"
        self._save(record)
        return {"status": "success", "rolled_back": True, "record": str(self.layout.migration)}


def main(argv=None, home=None):
    parser = argparse.ArgumentParser(description="Complete migration and rollback without triggering business execution")
    parser.add_argument("action", choices=("runtime", "preview", "apply", "status", "rollback"))
    parser.add_argument("--python", type=Path)
    parent = Path(__file__).resolve().parents[2].parent
    parser.add_argument("--tc-root", type=Path, default=parent / "T-C")
    parser.add_argument("--tg-root", type=Path, default=parent / "T-G")
    parser.add_argument("--user-root", type=Path)
    args = parser.parse_args(argv)
    layout = Layout.resolve(home)
    if args.action == "runtime":
        if args.python is None:
            raise ConfigError("runtime requires --python pointing to an existing 3.15 interpreter")
        result = setup_runtime(layout, args.python)
    elif args.action == "status":
        result = read_json(layout.migration) if layout.migration.exists() else {"status": "not_migrated"}
    else:
        if home and args.action in {"apply", "rollback"} and args.user_root is None:
            raise ConfigError("Isolated --home migration requires explicit --user-root; real user services remain unchanged")
        migration = Migrator(layout, args.tc_root, args.tg_root, user_root=args.user_root)
        if args.action == "preview":
            result = migration.preview()
        else:
            with write_lock(layout.paths.state):
                result = migration.apply() if args.action == "apply" else migration.rollback()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
