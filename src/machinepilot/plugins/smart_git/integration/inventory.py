"""Read-only local Git repository discovery adapter.

Scans local directory trees using the Python 3.14 standard library and read-only git subprocesses,
returning JSON-serializable repository records, errors, and scan status.
"""

from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Iterable
import json
import os
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse


# Default excluded dependency, cache, data, and build-output directory names
DEFAULT_EXCLUDED_DIR_NAMES: tuple[str, ...] = (
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".tox",
    ".nox",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    "dist",
    "build",
    "target",
    "vendor",
    ".gradle",
    ".cargo",
    ".npm",
    ".pnpm-store",
    ".yarn",
    "Pods",
    "DerivedData",
    "data",
    "datasets",
    "logs",
    "runs",
    "artifacts",
    "snapshots",
    "tmp",
    "temp",
    ".tmp",
    "archive",
    "backups",
    ".worktrees",
    "worktrees",
    ".omc",
    ".agentos",
    "site-packages",
    "envs",
    "input_capture",
    "s4_replay_outbox",
    ".next",
    ".nuxt",
    ".svelte-kit",
    "coverage",
    "htmlcov",
    ".eggs",
    ".terraform",
    ".direnv",
)

# Instruction filenames at the repository root
INSTRUCTION_FILENAMES: tuple[str, ...] = ("CLAUDE.md", "AGENTS.md")

# Read-only git subprocess timeout in seconds
_GIT_TIMEOUT_SECONDS = 10


def _build_git_env() -> dict[str, str]:
    """Build a read-only git environment with optional locks and interactive credential prompts disabled."""
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def _run_git(repo_path: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a read-only git command in the selected repository without a shell."""
    return subprocess.run(
        ["git", "-C", repo_path, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_build_git_env(),
        timeout=_GIT_TIMEOUT_SECONDS,
        check=False,
    )


def parse_github_repo(remote_url: str) -> str | None:
    """Extract github.com owner/repo from a remote URL, stripping all credentials.

    Accept only github.com https://, ssh://, and scp-style (user@github.com:owner/repo) URLs.
    Return None for other hosts or invalid formats; never echo the original URL.
    """
    raw = remote_url.strip()
    if not raw:
        return None

    path_part = ""
    if "://" in raw:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("https", "ssh"):
            return None
        hostname = (parsed.hostname or "").lower()
        if hostname != "github.com":
            return None
        path_part = parsed.path or ""
    else:
        # Handle scp-style addresses such as git@github.com:owner/repo.git
        if ":" not in raw:
            return None
        host_section, path_part = raw.split(":", 1)
        if "@" in host_section:
            _, host_section = host_section.rsplit("@", 1)
        if host_section.lower() != "github.com":
            return None

    cleaned = path_part.strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    cleaned = cleaned.strip("/")
    parts = [part for part in cleaned.split("/") if part]
    if len(parts) != 2:
        return None
    owner, repo = parts
    return f"{owner}/{repo}"


def _parse_porcelain_z(payload: str) -> int:
    """Parse git status --porcelain -z and count changes, correctly merging rename/copy records."""
    if not payload:
        return 0
    tokens = payload.split("\0")
    count = 0
    idx = 0
    total = len(tokens)
    while idx < total:
        entry = tokens[idx]
        if not entry:
            idx += 1
            continue
        count += 1
        status_xy = entry[:2]
        # R (rename) and C (copy) in porcelain -z include a second NUL-delimited original-path field
        if "R" in status_xy or "C" in status_xy:
            idx += 2
        else:
            idx += 1
    return count


def _collect_instruction_files(repo_path: str) -> list[str]:
    """Collect actual root-level CLAUDE.md and AGENTS.md paths without following symlinks."""
    found: list[str] = []
    for name in INSTRUCTION_FILENAMES:
        candidate = os.path.join(repo_path, name)
        try:
            if not os.path.islink(candidate) and os.path.isfile(candidate):
                found.append(os.path.realpath(candidate))
        except OSError:
            continue
    return found


def _extract_github_remote(repo_path: str) -> str | None:
    """Read repository remotes and extract redacted github.com owner/repo."""
    try:
        origin_res = _run_git(repo_path, ["config", "--get", "remote.origin.url"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if origin_res.returncode == 0:
        parsed = parse_github_repo(origin_res.stdout)
        if parsed is not None:
            return parsed

    try:
        all_res = _run_git(repo_path, ["config", "--get-regexp", r"^remote\..*\.url$"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if all_res.returncode != 0:
        return None
    for line in all_res.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            parsed = parse_github_repo(parts[1])
            if parsed is not None:
                return parsed
    return None


def _inspect_repository(repo_path: str) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Collect one repository record through read-only git commands.

    Return (repo_record, git_dir, error_message).
    """
    try:
        rev_res = _run_git(
            repo_path,
            ["rev-parse", "--path-format=absolute", "--git-common-dir", "--git-dir"],
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, None, f"git rev-parse failed: {type(exc).__name__}"

    if rev_res.returncode != 0:
        return None, None, "git rev-parse failed: not a valid git repository"

    lines = [line.strip() for line in rev_res.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return None, None, "git rev-parse failed: incomplete git-dir output"

    common_dir = os.path.realpath(lines[0])
    git_dir = os.path.realpath(lines[1])

    head_sha: str | None = None
    try:
        head_res = _run_git(repo_path, ["rev-parse", "--verify", "HEAD"])
        if head_res.returncode == 0:
            head_sha = head_res.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        head_sha = None

    default_branch: str | None = None
    try:
        branch_res = _run_git(
            repo_path,
            ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"],
        )
        if branch_res.returncode == 0:
            ref = branch_res.stdout.strip()
            prefix = "refs/remotes/origin/"
            if ref.startswith(prefix):
                default_branch = ref[len(prefix) :] or None
            elif ref:
                default_branch = ref
    except (OSError, subprocess.TimeoutExpired):
        default_branch = None

    github_repo = _extract_github_remote(repo_path)
    instruction_files = _collect_instruction_files(repo_path)

    # Never mark a repository clean (dirty=False) after a failed or timed-out status check
    dirty = True
    dirty_count = 0
    status_error: str | None = None
    try:
        status_res = _run_git(repo_path, ["status", "--porcelain", "-z"])
        if status_res.returncode == 0:
            dirty_count = _parse_porcelain_z(status_res.stdout)
            dirty = dirty_count > 0
        else:
            status_error = f"git status failed with exit code {status_res.returncode}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        status_error = f"git status failed: {type(exc).__name__}"

    record: dict[str, Any] = {
        "path": repo_path,
        "common_dir": common_dir,
        "github_repo": github_repo,
        "default_branch": default_branch,
        "head": head_sha,
        "dirty": dirty,
        "dirty_count": dirty_count,
        "instruction_files": instruction_files,
    }
    if status_error is not None:
        record["error"] = status_error

    return record, git_dir, None


def _is_excluded_path(path: str, excluded_paths: tuple[str, ...]) -> bool:
    """Check whether a normalized path matches or lies below an explicit exclusion."""
    for ex in excluded_paths:
        if path == ex or path.startswith(ex + os.sep):
            return True
    return False


def discover(
    roots: Iterable[str],
    excluded: Iterable[str] = (),
    max_dirs: int = 50000,
) -> dict[str, Any]:
    """Discover Git repositories read-only under the supplied roots and return JSON-serializable results.

    Arguments:
        roots: Root paths to scan.
        excluded: Explicitly excluded directory paths.
        max_dirs: Maximum visited directories; stop strictly at the limit and set truncated=True.
    """
    excluded_dir_names = set(DEFAULT_EXCLUDED_DIR_NAMES)
    normalized_excluded = tuple(
        sorted({os.path.realpath(os.path.abspath(p)) for p in excluded if p})
    )
    exclusions_summary: list[str] = [
        f"dir_name:{name}" for name in DEFAULT_EXCLUDED_DIR_NAMES
    ] + [f"path:{path}" for path in normalized_excluded]

    errors: list[dict[str, str]] = []
    # Deduplicate by common_dir, recording (is_primary_worktree, record)
    repos_by_common_dir: dict[str, tuple[bool, dict[str, Any]]] = {}
    visited_dirs = 0
    truncated = False

    queue: deque[str] = deque()
    seen_dirs: set[str] = set()

    for raw_root in roots:
        if not raw_root:
            errors.append({"path": str(raw_root), "error": "empty root path"})
            continue
        abs_root = os.path.abspath(raw_root)
        if not os.path.exists(abs_root):
            errors.append({"path": abs_root, "error": "root path does not exist"})
            continue
        if not os.path.isdir(abs_root):
            errors.append({"path": abs_root, "error": "root path is not a directory"})
            continue
        real_root = os.path.realpath(abs_root)
        if _is_excluded_path(real_root, normalized_excluded):
            continue
        if real_root not in seen_dirs:
            seen_dirs.add(real_root)
            queue.append(real_root)

    while queue:
        if visited_dirs >= max_dirs:
            truncated = True
            break

        current_dir = queue.popleft()
        visited_dirs += 1

        try:
            with os.scandir(current_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            errors.append({"path": current_dir, "error": f"scan failed: {exc.strerror or type(exc).__name__}"})
            continue

        has_git_marker = False
        child_dirs: list[str] = []

        for entry in entries:
            name = entry.name
            if name == ".git":
                # Recognize .git directories and files (worktrees/submodules), without following symlinks
                try:
                    if not entry.is_symlink():
                        has_git_marker = True
                except OSError:
                    pass
                continue

            if name in excluded_dir_names:
                continue

            try:
                # Never follow symlinks
                if entry.is_dir(follow_symlinks=False):
                    child_real = os.path.realpath(entry.path)
                    if not _is_excluded_path(child_real, normalized_excluded) and child_real not in seen_dirs:
                        seen_dirs.add(child_real)
                        child_dirs.append(child_real)
            except OSError:
                continue

        if has_git_marker:
            record, git_dir, repo_err = _inspect_repository(current_dir)
            if repo_err is not None:
                errors.append({"path": current_dir, "error": repo_err})
            elif record is not None and git_dir is not None:
                common_dir = record["common_dir"]
                is_primary = git_dir == common_dir
                existing = repos_by_common_dir.get(common_dir)
                if existing is None:
                    repos_by_common_dir[common_dir] = (is_primary, record)
                else:
                    prev_primary, prev_record = existing
                    # Prefer the primary worktree (git_dir == common_dir) per common_dir, then stable lexicographic path order
                    if (is_primary and not prev_primary) or (
                        is_primary == prev_primary and record["path"] < prev_record["path"]
                    ):
                        repos_by_common_dir[common_dir] = (is_primary, record)

        # Continue descending to discover nested repositories
        queue.extend(child_dirs)

    repositories = sorted(
        (item[1] for item in repos_by_common_dir.values()),
        key=lambda r: r["path"],
    )

    return {
        "repositories": repositories,
        "errors": errors,
        "truncated": truncated,
        "visited_dirs": visited_dirs,
        "exclusions": exclusions_summary,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: accept one or more roots and emit JSON discovery results."""
    parser = argparse.ArgumentParser(description="Discover local Git repositories read-only and emit a JSON inventory.")
    parser.add_argument("roots", nargs="+", help="Root directory paths to scan")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Directory path to exclude (repeatable)",
    )
    parser.add_argument(
        "--max-dirs",
        type=int,
        default=50000,
        help="Maximum directories to scan (default: 50000)",
    )
    args = parser.parse_args(argv)
    result = discover(args.roots, excluded=args.exclude, max_dirs=args.max_dirs)
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
