#!/usr/bin/env python3
"""Local Baton entry point for discovery, policy configuration, isolated snapshots, and scheduling; reuses the publication state machine."""
from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import subprocess
import sys
import tempfile
import time
import tomllib
import zlib

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home()
CONFIG = Path(os.environ.get('MACH_GIT_CONFIG', HOME / '.config/machinepilot/git'))
STATE = Path(os.environ.get('MACH_GIT_STATE', HOME / '.local/state/machinepilot/git'))
RUNTIME = Path(os.environ.get('MACH_GIT_PYTHON', Path(os.environ.get('XDG_DATA_HOME', HOME / '.local/share')) / 'machinepilot/runtimes/git/bin/python'))
ROOTS = [HOME / p for p in ("PycharmProjects", "SeatMux", "crypto-quant-clone", "PychProjects", "PychromProjects", "PyCharmMiscProject")]


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, filename)
    obj = importlib.util.module_from_spec(spec)
    sys.modules[name] = obj
    spec.loader.exec_module(obj)
    return obj


loader = module("local_baton_loader", ROOT / "integration/run_baton.py")
inventory = module("local_git_inventory", ROOT / "integration/inventory.py")


def command(args, *, cwd=None, data=None, timeout=60, check=True):
    result = subprocess.run(args, cwd=cwd, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, env=os.environ.copy())
    if check and result.returncode:
        # Do not echo command arguments or stderr; they may contain remotes, credentials, or private file content.
        raise RuntimeError(f"{Path(str(args[0])).name} failed with exit code {result.returncode}")
    return result


def git(path, *args, **kwargs):
    return command(["git", "-C", str(path), *args], **kwargs)


def write_json(path, value):
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def toml_value(value):
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    raise TypeError(type(value).__name__)


def toml_text(data, prefix="", array=False):
    lines = []
    if prefix:
        lines.append(("[[" if array else "[") + prefix + ("]]" if array else "]"))
    for key, value in data.items():
        if not isinstance(value, dict) and not (isinstance(value, list) and value and isinstance(value[0], dict)):
            lines.append(json.dumps(key) + " = " + toml_value(value))
    for key, value in data.items():
        nested = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            lines.append(toml_text(value, nested))
        elif isinstance(value, list) and value and isinstance(value[0], dict):
            lines.extend(toml_text(v, nested, array=True) for v in value)
    return "\n".join(lines) + "\n"


def scan_inventory():
    exclusions = [ROOT / "vendor", ROOT / "runtime", STATE,
                  HOME / "PycharmProjects/crypto-quant/docs/05-证据",
                  HOME / "PycharmProjects/crypto-quant/results",
                  HOME / "PycharmProjects/crypto-quant/infra/runtime",
                  HOME / "PycharmProjects/crypto-quant/requirements/cap/reports",
                  HOME / "PycharmProjects/crypto-quant/requirements/cap/work",
                  HOME / "PycharmProjects/crypto-quant-clone/files/requirements/cap",
                  HOME / "crypto-quant-clone/files/requirements/cap",
                  HOME / "PycharmProjects/toolbox/AMI/storage"]
    found = inventory.discover([str(p) for p in ROOTS if p.is_dir()], [str(p) for p in exclusions], max_dirs=100000)
    write_json(STATE / "discovery.json", found)
    return found


def policy_for(record):
    slug = record["github_repo"]
    if not slug or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug):
        slug = "local/repo-" + format(zlib.crc32(record["path"].encode()), "08x")
    branch = record["default_branch"]
    if not branch:
        ref = git(record["path"], "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
        branch = ref.stdout.decode().strip() if ref.returncode == 0 else ""
    excluded = ("seatmux" in slug.lower() or "llm_gateway" in record["path"] or Path(record["path"]).resolve() in (ROOT, Path(__file__).resolve().parents[5]))
    return {"id": slug, "source": record["path"], "base_branch": branch,
            "github": record["github_repo"], "mode": "disabled" if excluded else "review", "test_command": "",
            "auto_merge": False, "scan_areas": ["."],
            "reason": "Model/credential infrastructure or session-retention restrictions prevent automatic invocation" if excluded else "Review-only by default; discovery does not authorize publication"}


def initialize():
    found = scan_inventory()
    incomplete = bool(found["truncated"] or found["errors"])
    # Unreadable directories remain unknown; do not retry with elevated privileges or block read-only review of confirmed repositories.
    existing = {}
    settings = {"scan_interval_hours": 6, "max_repositories_per_run": 2, "paused": False}
    path = CONFIG / "policy.json"
    if path.exists():
        old = json.loads(path.read_text())
        existing = {p["id"]: p for p in old["repositories"]}
        settings.update({k: v for k, v in old.items() if k != "repositories"})
    policies = {key: dict(value) for key, value in existing.items()} if incomplete else {}
    seen = set()
    for record in found["repositories"]:
        if not record["head"]:
            continue
        candidate = policy_for(record)
        slug = candidate["id"]
        # Prefer actual development roots over spare HOME clones; avoid duplicate publication queues for one remote.
        if slug in seen:
            continue
        seen.add(slug)
        previous = existing.get(slug)
        constrained = candidate["mode"] == "disabled"
        constrained_reason = candidate["reason"]
        if previous and previous["source"] == candidate["source"]:
            candidate.update(previous)
        if constrained:
            candidate.update(mode="disabled", reason=constrained_reason)
        candidate.pop("auto_promote_findings", None)
        candidate.pop("deploy_workflow", None)
        policies[slug] = candidate
    write_json(path, {**settings, "repositories": list(policies.values())})
    render_config(list(policies.values()))
    maintainers = [p for p in policies.values() if p["mode"] == "maintain"]
    if maintainers:
        render_config(maintainers, publishing=True)
    return found, list(policies.values())


def render_config(policies, *, publishing=False):
    with (ROOT / "vendor/baton/config.example.toml").open("rb") as stream:
        data = tomllib.load(stream)
    paths = data["paths"]
    workspace = STATE / "publish" if publishing else STATE
    paths.update(agent_home=str(ROOT), clones=str(workspace / "clones"), wt_root=str(workspace / "worktrees"),
                 state=str(STATE), logs=str(STATE / "logs"), ctx=str(workspace / "ctx"),
                 self_dir=str(ROOT / "vendor/baton/bin"), matt_skills_root=str(STATE / "no-plugins"))
    data["scheduling"].update(auto_merge=publishing, max_parallel=1, chain_max=1, scan=False,
                              cross_review=False, max_review_rounds=2, max_verify_fixes=2)
    data.pop("advisor", None)
    data.pop("retrospectives", None)
    vendor = copy.deepcopy(data["vendors"]["claude"])
    vendor.update(max_minutes=10, fallback_models=[], quota_probe_model="local_main")
    data["vendors"] = {"claude": vendor}
    models = data["models"]
    for key in models:
        if key.startswith("budget_"):
            models[key] = 2
    models["aliases"] = {"local_main": "agentos-superior"}
    models["routes"] = {key: {"claude": {"model": "local_main", "effort": "high"}}
                        for key in ("dev", "fix", "review", "screenshot_review", "spec_review", "spec", "scan")}
    if publishing:
        models["aliases"]["local_review"] = "agentos-subordinate"
        for role in ("review", "screenshot_review", "spec_review"):
            models["routes"][role]["claude"]["model"] = "local_review"
    data["preferences"] = {}
    data["environment"].update(path_prefix=[str(HOME / ".local/bin"), "/usr/bin", "/bin"],
        gocache=str(STATE / "cache/go-build"), gomodcache=str(STATE / "cache/go-mod"),
        gotmpdir=str(STATE / "cache/go-tmp"), npm_config_store_dir=str(STATE / "cache/npm"),
        node_compile_cache=str(STATE / "cache/node"))
    data["log_retention"] = {"max_age_days": 7, "max_total_bytes": 25 * 1024 * 1024}
    template = data["repos"][0]
    repos = []
    for policy in policies:
        if not policy["base_branch"]:
            continue
        native_sandbox = policy.get("native_sandbox", True)
        if type(native_sandbox) is not bool:
            raise ValueError("native_sandbox must be an explicit boolean")
        entry = copy.deepcopy(template)
        slug = policy["id"]
        verify_hook = ""
        if publishing:
            if policy["mode"] != "maintain" or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug):
                raise ValueError("Publication configuration accepts only explicitly registered maintenance repositories")
            wrapper = CONFIG / "verify" / (slug + ".sh")
            from machinepilot.layout import launch_argv
            argv = launch_argv('git', 'verify', '--repo', slug, '--worktree', python=RUNTIME)
            write_text(wrapper, '#!/usr/bin/env bash\nset -euo pipefail\nexec ' + shlex.join(argv) + ' "$1" --base "$2"\n')
            wrapper.chmod(0o700)
            verify_hook = str(wrapper)
        entry.update(gh_repo=slug, owner=policy.get("publisher", slug.split("/")[0]), base_branch=policy["base_branch"],
                     scan_areas=policy["scan_areas"], ci_command=policy["test_command"] or "false",
                     auto_merge=publishing and bool(policy["auto_merge"]), advisor=False, signoff=False,
                     screenshot_review=False, env_files=str(STATE / "no-secrets"),
                     secret_env_file=str(STATE / "no-secrets/.secrets"), secret_env_keys=[],
                     prompt_dir=str(ROOT / "integration/prompts") if publishing else "", verify_hook=verify_hook, gate_hook="", nightly_hook="",
                     owner_review_paths=[".github/*", ".claude/*", "CLAUDE.md", "AGENTS.md"],
                     areas={}, env={"GIT_STEWARD_NATIVE_SANDBOX": "1" if native_sandbox else "0"} if publishing else {},
                     prompt_notes={})
        repos.append(entry)
    if not repos:
        raise RuntimeError("No repository has a verifiable commit and branch")
    data["repos"] = repos
    text = toml_text(data)
    write_text(CONFIG / ("publish-baton.toml" if publishing else "baton.toml"), text)


def environment():
    # Authentication remains with its original configuration owner; do not copy configuration or output keys.
    settings = json.loads((HOME / ".claude/settings.json").read_text())
    allowed = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL",
               "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
               "CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE", "OMC_ROUTING_FORCE_INHERIT"}
    for key, value in settings.get("env", {}).items():
        if key in allowed:
            os.environ[key] = str(value)
    for key in ("CLAUDECODE", "CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_PARENT_SESSION"):
        os.environ.pop(key, None)
    os.environ.update(GIT_STEWARD_LOCAL="1", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
                      HTTPS_PROXY="http://127.0.0.1:7890", HTTP_PROXY="http://127.0.0.1:7890",
                      NO_PROXY="127.0.0.1,localhost,::1", no_proxy="127.0.0.1,localhost,::1")
    os.environ["PATH"] = str(HOME / ".local/bin") + ":/usr/bin:/bin"


def resources():
    free_disk = shutil.disk_usage(STATE).free
    memory = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        memory[key] = int(value.split()[0]) * 1024
    reasons = []
    if free_disk < 8 * 1024**3:
        reasons.append("Less than 8 GiB disk space available")
    if memory["MemAvailable"] < 2 * 1024**3:
        reasons.append("Less than 2 GiB RAM available")
    if memory.get("SwapTotal", 0) and memory["SwapFree"] < memory["SwapTotal"] * 0.1:
        reasons.append("Swap is nearly full")
    if os.getloadavg()[0] > (os.cpu_count() or 1):
        reasons.append("Load exceeds the logical CPU count")
    owned = [STATE / name for name in ("clones", "worktrees", "ctx", "scratch", "publish") if (STATE / name).exists()]
    size = 0
    if owned:
        sizes = command(["du", "-sk", *map(str, owned)], timeout=15).stdout.decode().splitlines()
        size = sum(int(row.split()[0]) * 1024 for row in sizes)
    if size >= 2 * 1024**3:
        reasons.append("Owned worktree reached the 2 GiB pause threshold; tasks and user data will not be deleted automatically")
    return {"disk_free_bytes": free_disk, "memory_available_bytes": memory["MemAvailable"],
            "workspace_bytes": size, "blocked": reasons}


def instruction_context(policy):
    """The host supplies explicit instruction files; the model need not explore outside its worktree."""
    source = Path(policy["source"]).resolve()
    directories = [p for p in reversed((source, *source.parents)) if p == source or (p.is_relative_to(HOME) and p != HOME)]
    files = [HOME / ".claude/CLAUDE.md"]
    files.extend(directory / name for directory in directories for name in ("CLAUDE.md", "AGENTS.md"))
    sections = []
    for file in files:
        if file.is_file() and not file.is_symlink():
            sections.append(f"\n## {file}\n\n" + file.read_text())
    text = "\n".join(sections)
    if len(text.encode()) > 128 * 1024:
        raise RuntimeError("Applicable instructions exceed 128 KiB; instructions are not truncated and the model is not started")
    return text


def input_version(policy):
    source = Path(policy["source"])
    head = git(source, "rev-parse", "HEAD").stdout.decode().strip()
    patch = git(source, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD", timeout=30).stdout
    if len(patch) > 8 * 1024**2:
        raise RuntimeError("Uncommitted tracked changes exceed 8 MiB; preserve the original repository and skip explicitly rather than silently omit review")
    # Used only for incremental review caching, not acceptance signatures or integrity manifests.
    digest = hashlib.blake2b(head.encode() + patch, digest_size=16)
    digest.update(instruction_context(policy).encode())
    return head, patch, digest.hexdigest()


def snapshot(policy, invocation, patch=None, *, source_head=None):
    """Operate only on owned clones; include uncommitted tracked changes without copying untracked files or keys."""
    source = Path(policy["source"])
    clone = invocation.dirs.clone
    branch = invocation.repo.base_branch
    clone.parent.mkdir(parents=True, exist_ok=True)
    if not clone.exists():
        command(["git", "init", "-q", str(clone)])
        if policy["github"]:
            git(clone, "remote", "add", "origin", "git@github.com:" + policy["github"] + ".git")
    git(clone, "-c", "protocol.file.allow=always", "fetch", "--depth=1", "--no-tags",
        source.as_uri(), "+HEAD:refs/remotes/local/source", timeout=90)
    if source_head and git(clone, "rev-parse", "refs/remotes/local/source").stdout.decode().strip() != source_head:
        raise RuntimeError("Source HEAD changed during snapshot creation; mixed versions will not be reviewed in this round")
    git(clone, "checkout", "--detach", "--force", "refs/remotes/local/source")
    if patch is None:
        _, patch, _ = input_version(policy)
    if patch:
        git(clone, "apply", "--index", "--binary", "-", data=patch)
        git(clone, "-c", "user.name=Local Review", "-c", "user.email=local@localhost", "commit", "-q",
            "-m", "Read-only review snapshot of locally tracked files")
    # Include explicitly present untracked root instructions in the read-only snapshot, never arbitrary untracked content.
    changed_instructions = []
    for filename in ("CLAUDE.md", "AGENTS.md"):
        original = source / filename
        if original.is_file() and not original.is_symlink():
            target = clone / filename
            if not target.exists() or target.read_bytes() != original.read_bytes():
                target.write_bytes(original.read_bytes())
                changed_instructions.append(filename)
    if changed_instructions:
        git(clone, "add", "--", *changed_instructions)
        git(clone, "-c", "user.name=Local Review", "-c", "user.email=local@localhost", "commit", "-q", "-m", "Preserve effective local repository instructions")
    # Exclude common credential files from model-readable scan worktrees even when accidentally tracked.
    tracked = git(clone, "ls-files", "-z").stdout.decode().split("\0")
    secrets = [name for name in tracked if name and (
        any(part.startswith(".env") or part in (".ssh", ".aws") for part in Path(name).parts)
        or Path(name).suffix.lower() in (".key", ".pem", ".p12", ".pfx")
        or Path(name).name in ("credentials.json", "instance.json"))]
    if secrets:
        git(clone, "rm", "-q", "-f", "--", *secrets)
        git(clone, "-c", "user.name=Local Review", "-c", "user.email=local@localhost", "commit", "-q",
            "-m", "Exclude common credential files from model-readable snapshots")
    head = git(clone, "rev-parse", "HEAD").stdout.decode().strip()
    git(clone, "update-ref", "refs/remotes/origin/" + branch, head)
    git(clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/" + branch)
    return head


def run_one(policy, config, *, force=False, interval_hours=6):
    if policy["mode"] == "disabled":
        return {"repository": policy["id"], "status": "disabled", "reason": policy["reason"]}
    if policy["mode"] == "maintain":
        if not policy.get("allowed_paths") or not policy.get("validation", {}).get("commands"):
            raise RuntimeError("Maintenance mode requires explicit publication paths and a host verification policy")
        publisher = module("local_publish_driver", ROOT / "integration/publish.py")
        return publisher.run(policy, sys.modules[__name__], force=force, interval_hours=interval_hours)
    if policy["mode"] != "review":
        raise RuntimeError("Unknown repository mode; only disabled/review/maintain are allowed")
    from baton import initialization, local, scan, session, statefile
    invocation = session.create(config, repo=policy["id"])
    session.bind(invocation)
    receipt = invocation.dirs.state / "local-scan.json"
    previous = json.loads(receipt.read_text()) if receipt.exists() else {}
    if previous.get("status") == "blocked":
        return {"repository": policy["id"], "status": "blocked", "attempted": False, "reason": "A previous permission denial froze this task; explicit resolution is required without automatic replay"}
    source_head, patch, input_key = input_version(policy)
    if not force and previous.get("status") == "reviewed" and previous.get("input_key") == input_key and time.time() - previous.get("time", 0) < interval_hours * 3600:
        return {"repository": policy["id"], "status": "unchanged_recently_reviewed"}
    initialization.prepare(config)
    invocation.dirs.ctx.mkdir(parents=True, exist_ok=True)
    write_text(invocation.dirs.ctx / "local-instructions.md", instruction_context(policy))
    snapshot_head = snapshot(policy, invocation, patch, source_head=source_head)
    areas = policy.get("scan_areas") or ["."]
    index = int(previous.get("next_area", 0)) % len(areas)
    outcome, draft = scan.scan_area(invocation, index, areas[index])
    result = {"repository": policy["id"], "source_head": source_head, "snapshot_head": snapshot_head, "input_key": input_key,
              "outcome": outcome, "draft": draft, "time": time.time(), "next_area": index + 1,
              "scope": "Tracked files and applicable instructions, excluding common credential files and other untracked files", "status": "failed"}
    if outcome and "permission_denied" in outcome:
        result["status"] = "blocked"
    elif outcome and (outcome.startswith("SCAN: none") or (outcome.startswith("SCAN: found") and draft)):
        result["status"] = "reviewed"
    statefile.replace(receipt, json.dumps(result, ensure_ascii=False) + "\n")
    return result


def status():
    data = {"resources": resources(), "repositories": [], "publication_enabled": False}
    discovery = STATE / "discovery.json"
    if discovery.exists():
        found = json.loads(discovery.read_text())
        data["discovery"] = {"repositories": len(found["repositories"]), "errors": len(found["errors"]),
                             "truncated": found["truncated"], "details": str(discovery)}
    path = CONFIG / "policy.json"
    if not path.exists():
        return data
    settings = json.loads(path.read_text())
    data["paused"] = settings["paused"]
    for policy in settings["repositories"]:
        repo_state = STATE / "repos" / policy["id"]
        publishing = policy["mode"] == "maintain"
        receipt = repo_state / ("remote-scan.json" if publishing else "local-scan.json")
        tick = repo_state / "local-maintenance.json"
        data["publication_enabled"] |= publishing and not settings["paused"]
        data["repositories"].append({"id": policy["id"], "mode": policy["mode"], "source": policy["source"],
             "latest_review": json.loads(receipt.read_text()) if receipt.exists() else None,
             "latest_maintenance": json.loads(tick.read_text()) if publishing and tick.exists() else None,
             "permission_frozen": (repo_state / "local-permission-block.json").exists()})
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "discover", "doctor", "run", "status", "pause", "resume"))
    parser.add_argument("--repo")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    environment()
    if args.action == "discover":
        found = scan_inventory()
        print(json.dumps(found, ensure_ascii=False, indent=2))
        return 1 if found["truncated"] or found["errors"] else 0
    if args.action == "init":
        found, policies = initialize()
        print(json.dumps({"discovered": len(found["repositories"]), "configured": len(policies),
                          "discovery_status": "degraded" if found["truncated"] or found["errors"] else "complete",
                          "discovery_errors": len(found["errors"]), "truncated": found["truncated"],
                          "details": str(STATE / "discovery.json")}, ensure_ascii=False))
        return 0
    if args.action == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0
    path = CONFIG / "policy.json"
    policy = json.loads(path.read_text())
    if args.action in ("pause", "resume"):
        policy["paused"] = args.action == "pause"
        write_json(path, policy)
        print("Paused" if policy["paused"] else "Resumed")
        return 0
    loader.load_baton()
    from baton.config import load
    config = load(CONFIG / "baton.toml")
    if args.action == "doctor":
        result = resources()
        result["github_authenticated"] = command(["gh", "auth", "status"], check=False).returncode == 0
        result["cli_available"] = all(shutil.which(name) for name in ("claude", "gh", "git", "bwrap"))
        result["configuration_valid"] = True
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(bool(result["blocked"]) or not result["github_authenticated"] or not result["cli_available"])
    selected = [p for p in policy["repositories"] if (not args.repo or p["id"] == args.repo)
                and (args.repo or p["mode"] != "disabled")]
    if args.repo and not selected:
        raise RuntimeError("Repository is unregistered; publication targets cannot be added implicitly")
    if args.dry_run:
        print(json.dumps({"paused": policy["paused"], "planned": selected, "resources": resources()}, ensure_ascii=False, indent=2))
        return 0
    with (STATE / "local-run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("A local maintenance task is already running; skipping this round")
            return 0
        if policy["paused"]:
            print("Paused; no model call started")
            return 0
        from datetime import datetime
        from baton import log_retention
        def retain_logs():
            if config.paths.logs.exists():
                for message in log_retention.sweep(config.paths.logs, STATE, config.log_retention, datetime.now()):
                    print(message, flush=True)
        retain_logs()
        info = resources()
        if info["blocked"]:
            print(json.dumps(info, ensure_ascii=False))
            return 75
        # Prioritize unreviewed repositories so fixed ordering does not starve later repositories.
        def last_scan(p):
            file = STATE / "repos" / p["id"] / ("local-maintenance.json" if p["mode"] == "maintain" else "local-scan.json")
            return file.stat().st_mtime if file.exists() else 0
        selected.sort(key=last_scan)
        # Reserve the first slot for one existing maintenance task; order others by oldest review so new scans do not displace PR recovery.
        for entry in selected:
            repo_state = STATE / "repos" / entry["id"]
            receipt = repo_state / "remote-scan.json"
            if entry["mode"] == "maintain" and receipt.exists() and not (repo_state / "local-permission-block.json").exists():
                pending = json.loads(receipt.read_text())
                if pending.get("issue") and pending.get("status") != "blocked":
                    selected.remove(entry)
                    selected.insert(0, entry)
                    break
        failed = False
        handled = 0
        started = time.monotonic()
        for entry in selected:
            if handled >= policy.get("max_repositories_per_run", 2) or time.monotonic() - started > 1100:
                break
            if resources()["blocked"]:
                break
            try:
                result = run_one(entry, config, force=args.force, interval_hours=float(policy.get("scan_interval_hours", 6)))
            except Exception as error:
                result = {"repository": entry["id"], "status": "failed", "error": str(error), "time": time.time()}
                if entry["mode"] != "maintain":
                    write_json(STATE / "repos" / entry["id"] / "local-scan.json", result)
            if entry["mode"] == "maintain":
                # Record only this round; never overwrite remote-scan records containing issue-creation intent.
                write_json(STATE / "repos" / entry["id"] / "local-maintenance.json", {**result, "time": time.time()})
            print(json.dumps(result, ensure_ascii=False), flush=True)
            failed |= result["status"] == "failed" or (result["status"] == "blocked" and (result.get("attempted", True) or bool(args.repo)))
            if result["status"] not in ("unchanged_recently_reviewed", "blocked", "disabled"):
                handled += 1
        retain_logs()
        return 1 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"git-steward: {error}", file=sys.stderr)
        raise SystemExit(1)
