# Modified for MachinePilot (2026): local maintenance and platform integration; see THIRD_PARTY.md.
"""Local deployment constraints reuse Baton state, the native Claude sandbox, and existing guards."""
import json
import math
import os
from pathlib import Path
import subprocess
import time


def enabled():
    return os.environ.get("GIT_STEWARD_LOCAL") == "1"


def cost_path(state):
    return Path(state, "local-cost-" + time.strftime("%F") + ".json")


def cost(state):
    path = cost_path(state)
    if not path.exists():
        return {"known_usd": 0.0, "unknown_calls": 0}
    data = json.loads(path.read_text())
    if not isinstance(data.get("known_usd"), (int, float)) or not math.isfinite(data["known_usd"]):
        raise ValueError("Local usage record is corrupt; stop new invocations")
    return data


def record_cost(result):
    from . import session, statefile
    state = session.resolve().config.paths.state
    with statefile.locked(state):
        data = cost(state)
        amount = result.get("total_cost_usd")
        if isinstance(amount, (int, float)) and math.isfinite(amount) and amount >= 0:
            data["known_usd"] += amount
        else:
            data["unknown_calls"] += 1
        statefile.replace(cost_path(state), json.dumps(data) + "\n")


def settings(req, original):
    """Merge upstream guards for this service subprocesses only, without changing user or business-repository settings."""
    from . import session
    invocation = session.resolve()
    data = json.loads(Path(original).read_text())
    permissions = data.setdefault("permissions", {})
    permissions["defaultMode"] = "dontAsk"
    deny = permissions.setdefault("deny", [])
    for rule in ("Agent", "WebFetch", "WebSearch", "Bash(git push *)", "Bash(gh *)",
                 "Bash(curl *)", "Bash(wget *)"):
        if rule not in deny:
            deny.append(rule)
    home = Path.home()
    private = [str(home / p) for p in (".ssh", ".config/gh", ".local/share/keyrings", ".claude", ".config/git-steward", ".config/machinepilot")]
    for path in private:
        for rule in (f"Read(/{path}/**)", f"Edit(/{path}/**)"):
            if rule not in deny:
                deny.append(rule)
    data["attribution"] = {"commit": "", "pr": "", "sessionUrl": False}
    data["enableArtifact"] = False
    data["disableWorkflows"] = True
    data["disableClaudeAiConnectors"] = True
    data["disableBundledSkills"] = True
    allowed = [str(req.cwd), str(req.scratch), str(invocation.dirs.ctx)]
    common = subprocess.run(
        ["git", "-C", str(req.cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, timeout=10,
    )
    if common.returncode == 0:
        git_dir = Path(common.stdout.strip()).resolve()
        if git_dir.is_relative_to(invocation.config.paths.state.resolve()):
            allowed.append(str(git_dir))
    data["sandbox"] = {
        "enabled": True, "failIfUnavailable": True,
        "autoAllowBashIfSandboxed": False, "allowUnsandboxedCommands": False,
        "network": {"allowedDomains": [], "deniedDomains": ["*"], "strictAllowlist": True,
                    "allowAllUnixSockets": False},
        "filesystem": {"denyRead": [str(home)], "allowRead": allowed,
                       "allowWrite": allowed[:2] + allowed[3:],
                       "denyWrite": [str(invocation.config.source), str(Path(original).resolve())]},
        "credentials": {"envVars": [
            {"name": key, "mode": "deny"} for key in (
                "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                "GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
            )]},
    }
    native = dict(getattr(invocation.repo, "env", ())).get("GIT_STEWARD_NATIVE_SANDBOX", "1")
    if native not in ("0", "1"):
        raise ValueError("GIT_STEWARD_NATIVE_SANDBOX must be 0 or 1")
    if native == "0" and not req.readonly and req.role != "scan":
        # Only host-frozen configuration may explicitly disable this layer; never retry without a sandbox after failure.
        data["sandbox"].update(enabled=False, failIfUnavailable=False, allowUnsandboxedCommands=True)
    path = invocation.dirs.ctx / ("local-" + req.log.name + ".settings.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(data, stream)
    return path


def prepare_git_controls(cwd):
    """CLI startup creates an empty config.worktree; the host supplies it before establishing the protection baseline."""
    from . import session
    state = session.resolve().config.paths.state.resolve()
    for flag in ("--git-common-dir", "--absolute-git-dir"):
        result = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", flag],
                                capture_output=True, text=True, check=True, timeout=10)
        directory = Path(result.stdout.strip()).resolve()
        if not directory.is_relative_to(state):
            raise RuntimeError("Refusing to initialize a Git control directory not owned by this service")
        path = directory / "config.worktree"
        if path.is_symlink():
            raise RuntimeError("config.worktree must not be a symlink")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        except FileExistsError:
            continue
        os.close(fd)


def review_diff(req):
    """Read-only models have no Bash; the host supplies the exact diff rather than requesting out-of-scope Git access."""
    from . import session, statefile
    invocation = session.resolve()
    result = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(req.cwd), "diff",
                             "--no-ext-diff", "--no-textconv", "--no-renames", invocation.repo.base_ref + "...HEAD"],
                            capture_output=True, check=True, timeout=20)
    if len(result.stdout) > 8 * 1024**2:
        raise ValueError("Review diff exceeds 8 MiB; never truncate or claim complete review")
    path = invocation.dirs.ctx / ("local-" + req.log.stem + ".diff")
    statefile.replace(path, result.stdout.decode(), mode=0o600)
    return path


def freeze_permissions(req, *, reason="permission_denied"):
    """Latch actual permission or sandbox denials into existing repository state; later turns cannot bypass them and replay."""
    from . import session, statefile
    path = session.resolve().dirs.state / "local-permission-block.json"
    statefile.replace(path, json.dumps({"role": req.role, "log": str(req.log), "time": time.time(),
                                       "reason": reason}) + "\n", mode=0o600)


def before_push(wt, ref, *, lease=None):
    """Every actual push, including recovery attempts, consumes the frozen hook bound to the same clean HEAD."""
    from . import session
    invocation = session.resolve()
    repo = invocation.repo
    source, _, destination = ref.partition(":")
    destination = destination.removeprefix("refs/heads/") if destination else source
    if lease is not None or destination == repo.base_branch:
        raise ValueError("Local maintenance forbids force-push and direct pushes to the default branch")
    worktree = Path(wt).resolve(strict=True)
    root = invocation.dirs.worktrees.resolve()
    if worktree == root or not worktree.is_relative_to(root) or "publish" not in root.parts:
        raise ValueError("Only owned remote-maintenance worktrees may be published")
    if (invocation.dirs.state / "local-permission-block.json").exists():
        raise ValueError("Task already has a permission denial; publication forbidden")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(worktree), *args], timeout=20).strip()
    head = git("rev-parse", "HEAD")
    if git("rev-parse", source) != head or git("diff", "--no-ext-diff", "--no-textconv", "HEAD"):
        raise ValueError("Publication target is not the current clean candidate HEAD")
    expected = ("https://github.com/" + repo.gh_repo + ".git").encode()
    if git("remote", "get-url", "--push", "origin") != expected:
        raise ValueError("Publication remote is not the canonical GitHub target")
    hook = repo.verify_hook
    if not hook:
        raise ValueError("No host validation entry point; publication refused")
    result = subprocess.run([str(hook), str(worktree), repo.base_ref], capture_output=True, timeout=650,
                            preexec_fn=output_limit)
    if result.returncode != 0:
        raise ValueError("Host validation failed; do not push. Inspect repository validation logs")
    if git("rev-parse", "HEAD") != head or git("diff", "--no-ext-diff", "--no-textconv", "HEAD"):
        raise ValueError("Candidate changed after validation; do not push")


def output_limit():
    """Limit each subprocess output file; exceeding the limit fails rather than truncating and claiming success."""
    import resource
    size = 5 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))


def worker_env(env):
    env = dict(env)
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                "CLAUDECODE", "CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_PARENT_SESSION"):
        env.pop(key, None)
    env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] = "1"
    # The host supplies genuine identity in owned clones; model Git never reads global HOME configuration or credential helpers.
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env
