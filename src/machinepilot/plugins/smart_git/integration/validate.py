#!/usr/bin/env python3
"""Offline validation of host-frozen argv; never execute commands returned by the model."""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import time

HOME = Path.home()
CONFIG = Path(os.environ.get('MACH_GIT_CONFIG', HOME / '.config/machinepilot/git'))
STATE = Path(os.environ.get('MACH_GIT_STATE', HOME / '.local/state/machinepilot/git'))


def git(cwd, *args):
    result = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(cwd), *args],
                            capture_output=True, timeout=20, check=True)
    return result.stdout


def check_scope(cwd, base_ref, allowed):
    if not allowed:
        raise ValueError("No publication allowlist paths configured")
    paths = git(cwd, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z", base_ref).decode().split("\0")
    protected = {"CLAUDE.md", "AGENTS.md", ".env", "credentials.json", "instance.json", "CODEOWNERS"}
    for name in filter(None, paths):
        parts = Path(name).parts
        if (any(part in protected or part.startswith(".env.") for part in parts)
                or parts[0] in (".github", ".claude", ".githooks", "deploy", "storage")
                or any(part in ("migrations", ".ssh") for part in parts)
                or not any(fnmatch.fnmatchcase(name, pattern) for pattern in allowed)):
            raise ValueError(f"Publication path requires manual handling: {name}")
    return list(filter(None, paths))


def sandbox_argv(cwd, argv, readonly_mounts=()):
    cwd = Path(cwd).resolve(strict=True)
    command = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv"]
    for path in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/ld.so.cache", "/etc/ssl"):
        if Path(path).exists():
            command.extend(["--ro-bind", path, path])
    command.extend(["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/tmp/home",
                    "--bind", str(cwd), "/workspace", "--chdir", "/workspace"])
    controls = cwd / ".git"
    if controls.exists():
        command.extend(["--ro-bind", str(controls), "/workspace/.git"])
    private = [HOME / p for p in (".ssh", ".aws", ".claude", ".config", ".local/share/keyrings")]
    for mount in readonly_mounts:
        source = Path(mount["source"]).resolve(strict=True)
        target = Path(mount["target"])
        if (not target.is_absolute() or ".." in target.parts
                or not (str(target) == "/workspace/.venv" or target.is_relative_to("/opt/deps"))
                or any(source.is_relative_to(p) or p.is_relative_to(source) for p in private)):
            raise ValueError("Read-only dependency mounts must not override sandbox boundaries or include private host directories")
        command.extend(["--ro-bind", str(source), str(target)])
    command.extend(["--setenv", "HOME", "/tmp/home", "--setenv", "PATH", "/usr/bin:/bin",
                    "--setenv", "LANG", "C.UTF-8", "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
                    "--setenv", "PYTHONNOUSERSITE", "1", "--", *argv])
    return command


def limits():
    resource.setrlimit(resource.RLIMIT_FSIZE, (5 * 1024**2, 5 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run(cwd, specification, log_dir, *, owned_root):
    cwd, owned_root = Path(cwd).resolve(strict=True), Path(owned_root).resolve(strict=True)
    if cwd == owned_root or not cwd.is_relative_to(owned_root):
        raise ValueError("Validation must run inside the current repository owned publication worktree")
    commands = specification.get("commands")
    if not isinstance(commands, list) or not commands:
        raise ValueError("Validation argv is not frozen; publication refused")
    timeout = specification.get("timeout_seconds", 180)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 600:
        raise ValueError("Validation timeout must be from 1 to 600 seconds")
    before_head = git(cwd, "rev-parse", "HEAD")
    before_diff = git(cwd, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD")
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    logs = []
    deadline = time.monotonic() + timeout
    for index, item in enumerate(commands):
        argv = item.get("argv")
        targets = item.get("test_files", [])
        if not isinstance(argv, list) or not argv or any(not isinstance(x, str) or not x for x in argv):
            raise ValueError("Validation commands must be nonempty argv arrays")
        if Path(argv[0]).name in ("sh", "bash", "zsh", "fish"):
            raise ValueError("Validation entry point does not accept shell strings")
        if not isinstance(targets, list) or len(targets) > 3:
            raise ValueError("Each test batch must contain at most 3 files")
        is_test = any(Path(x).name in ("pytest", "py.test") for x in argv) or ("--test" in argv)
        if is_test and not targets:
            raise ValueError("Test commands must explicitly list test_files, not scan the whole repository")
        if any(x.startswith("-n") or x.startswith("--numprocesses") for x in argv):
            raise ValueError("Parallel test workers are forbidden")
        if is_test:
            marker = next(i for i, value in enumerate(argv) if Path(value).name in ("pytest", "py.test") or value == "--test")
            consume_value = False
            for value in argv[marker + 1:]:
                if consume_value:
                    consume_value = False
                elif value in ("-k", "-m"):
                    consume_value = True
                elif not value.startswith("-"):
                    raise ValueError("Test targets must come only from test_files; no extra argv directories")
        for name in targets:
            if not isinstance(name, str) or not (cwd / name.split("::", 1)[0]).resolve().is_relative_to(cwd):
                raise ValueError("Test path escapes the current worktree")
            if not (cwd / name.split("::", 1)[0]).is_file():
                raise ValueError("test_files must name actual files")
        path = log_dir / (time.strftime("%Y-%m-%d-%H%M%S") + f"-verify-{time.time_ns()}-{index}.log")
        logs.append(str(path))
        with path.open("wb") as output:
            process = subprocess.Popen(sandbox_argv(cwd, [*argv, *targets], specification.get("readonly_mounts", [])),
                stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, start_new_session=True, preexec_fn=limits)
            try:
                code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                return {"ok": False, "reason": "timeout", "logs": logs}
        if code != 0:
            return {"ok": False, "reason": "validation_failed", "returncode": code, "logs": logs}
    if git(cwd, "rev-parse", "HEAD") != before_head or git(cwd, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD") != before_diff:
        return {"ok": False, "reason": "candidate_changed", "logs": logs}
    return {"ok": True, "head": before_head.decode().strip(), "logs": logs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--worktree", type=Path, default=Path.cwd())
    parser.add_argument("--base")
    args = parser.parse_args()
    policies = json.loads((CONFIG / "policy.json").read_text())["repositories"]
    policy = next((p for p in policies if p["id"] == args.repo), None)
    if policy is None or policy["mode"] != "maintain":
        raise ValueError("Maintenance policy is not explicitly enabled for this repository")
    paths = check_scope(args.worktree, args.base or "origin/" + policy["base_branch"], policy["allowed_paths"])
    if not paths:
        raise ValueError("Candidate has no actual changes; do not publish an empty change")
    result = run(args.worktree, policy["validation"], STATE / "logs" / args.repo,
                 owned_root=STATE / "publish/worktrees" / args.repo)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Host validation did not complete: {error}", file=sys.stderr)
        raise SystemExit(1)
