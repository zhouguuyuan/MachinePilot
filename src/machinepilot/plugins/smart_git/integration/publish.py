"""Remote default-branch maintenance integration; Baton remains the sole issue, PR, and merge task owner."""
from __future__ import annotations

import json
from pathlib import Path
import re
import time
from urllib.parse import quote


def gh_json(host, *args):
    return json.loads(host.command(["gh", *args], timeout=90).stdout)


def remote_info(policy, host):
    slug = policy.get("github") or ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", slug) or slug.lower() != policy["id"].lower():
        raise ValueError("Maintenance target must explicitly match the canonical GitHub repository")
    if not policy.get("allowed_paths") or not policy.get("validation", {}).get("commands"):
        raise ValueError("Maintenance mode lacks frozen allowed paths or validation argv")
    info = gh_json(host, "repo", "view", slug, "--json", "nameWithOwner,defaultBranchRef,viewerPermission,isArchived")
    if info.get("isArchived") or info.get("viewerPermission") not in ("WRITE", "MAINTAIN", "ADMIN"):
        raise ValueError("Current GitHub identity lacks valid publication permission for this target")
    if info["nameWithOwner"].lower() != slug.lower() or info["defaultBranchRef"]["name"] != policy["base_branch"]:
        raise ValueError("Remote repository or default branch differs from the frozen policy")
    actor = gh_json(host, "api", "user")["login"]
    info["publisher"] = actor
    return info


def prepare_clone(policy, invocation, host, info):
    """Fetch only the remote canonical branch; never call review snapshot()."""
    clone = invocation.dirs.clone.resolve()
    expected_root = (host.STATE / "publish/clones").resolve()
    if not clone.is_relative_to(expected_root):
        raise ValueError("Publication clone must be physically separate from the local dirty review clone")
    url = "https://github.com/" + info["nameWithOwner"] + ".git"
    clone.parent.mkdir(parents=True, exist_ok=True)
    if not clone.exists():
        host.command(["git", "init", "-q", str(clone)])
        host.git(clone, "remote", "add", "origin", url)
    if host.git(clone, "remote", "get-url", "origin").stdout.decode().strip() != url:
        raise ValueError("Owned clone remote differs from the canonical target; preserve without overwriting")
    # Authentication comes only from the host gh helper; never write token URLs or modify global configuration.
    host.git(clone, "config", "--replace-all", "credential.helper", "")
    host.git(clone, "config", "--add", "credential.helper", "!gh auth git-credential")
    for key in ("user.name", "user.email"):
        value = host.command(["git", "config", "--global", "--get", key]).stdout.decode().strip()
        if not value:
            raise ValueError("Host lacks a genuine git commit identity")
        host.git(clone, "config", key, value)
    branch = policy["base_branch"]
    host.git(clone, "fetch", "--depth=50", "--no-tags", "origin",
             "+refs/heads/" + branch + ":refs/remotes/origin/" + branch, timeout=120)
    head = host.git(clone, "rev-parse", "refs/remotes/origin/" + branch).stdout.decode().strip()
    live = gh_json(host, "api", f"repos/{info['nameWithOwner']}/git/ref/heads/{quote(branch, safe='')}")
    if live.get("object", {}).get("sha") != head:
        raise RuntimeError("Remote default branch changed during preparation; do not mix versions in this round")
    host.git(clone, "checkout", "--detach", "--force", "refs/remotes/origin/" + branch)
    host.git(clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/" + branch)
    return head


def file_finding(policy, invocation, receipt, path, host, info):
    """Create only this tool-owned remote-source task; do not blindly retry unknown creation outcomes."""
    from baton import pr
    issue = receipt.get("issue")
    if issue:
        return str(issue)
    marker = receipt.get("filing_intent")
    if marker:
        rows = gh_json(host, "api", f"repos/{info['nameWithOwner']}/issues?state=all&per_page=100")
        matches = [r for r in rows if "pull_request" not in r and marker in (r.get("body") or "")
                   and r.get("user", {}).get("login", "").lower() == info["publisher"].lower()]
        if len(matches) != 1:
            raise RuntimeError("Issue creation cannot be uniquely confirmed; preserve intent without creating a duplicate")
        receipt["issue"] = str(matches[0]["number"])
        host.write_json(path, receipt)
        return receipt["issue"]
    draft = receipt.get("draft")
    if receipt.get("source_kind") != "remote-default" or not draft or not receipt.get("head"):
        raise ValueError("Only findings bound to the remote default-branch SHA can enter maintenance")
    draft = Path(draft)
    if not draft.resolve().is_relative_to((invocation.dirs.state / "scan-drafts").resolve()):
        raise ValueError("Finding is outside the current repository Baton draft directory")
    title = Path(str(draft) + ".title").read_text().strip()
    text = Path(str(draft) + ".md").read_text()
    if not title or len(title) > 90 or not text or len(text.encode()) > 65536:
        raise ValueError("Invalid finding title or body")
    marker = f"<!-- local-maintenance source=remote-default base={receipt['head']} draft={draft.name} -->"
    receipt["filing_intent"] = marker
    host.write_json(path, receipt)  # Persist intent before GitHub side effects; after a crash, inspect actual results first.
    body = Path(str(draft) + ".body")
    host.write_text(body, text.rstrip() + "\n\n" + marker + "\n")
    created, labels = pr.create_issue(info["nameWithOwner"], title=title, body_file=str(body),
        labels=("ready-for-agent",), allow_unlabelled=False, context="remote default maintenance")
    if created.returncode != 0 or "ready-for-agent" not in labels:
        raise RuntimeError("Maintenance issue creation is unconfirmed; do not resend, await remote reconciliation")
    issue = created.stdout.strip().rsplit("/", 1)[-1]
    if not issue.isdecimal():
        raise RuntimeError("Invalid maintenance issue URL; preserve creation intent")
    receipt["issue"] = issue
    host.write_json(path, receipt)
    return issue


def deployment_results(policy, invocation, issue, host):
    from baton import pr, pr_contract
    history = pr.issue_history(policy["github"], issue) if issue else []
    results = []
    if history is None:
        results.append({"status": "unknown", "reason": "pr_history_unavailable"})
        history = []
    numbers = {str(item["number"]) for item in history}
    # Existing Baton merge markers own recovery; do not maintain a separate deployment queue.
    numbers.update(p.name.removeprefix("task-merged-pr-")
                   for p in invocation.dirs.state.glob("task-merged-pr-*")
                   if p.name.removeprefix("task-merged-pr-").isdigit())
    for number in sorted(numbers, key=int):
        data = pr.view(number, "state,mergeCommit,baseRefName,body,headRefName")
        if not data or data.get("state") != "MERGED" or data.get("baseRefName") != policy["base_branch"]:
            continue
        try:
            related, completion = pr_contract.relation(data)
        except ValueError:
            continue
        if not related or (issue and str(related) != str(issue) and not (invocation.dirs.state / f"task-merged-pr-{number}").exists()):
            continue
        sha = (data.get("mergeCommit") or {}).get("oid") or ""
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            results.append({"pr": number, "status": "unknown", "reason": "merge_sha_unavailable"})
            continue
        deploy = policy.get("deploy", {})
        if deploy.get("type") == "command" and deploy.get("approved") is True:
            live = gh_json(host, "api", f"repos/{policy['github']}/git/ref/heads/{quote(policy['base_branch'], safe='')}")
            if live.get("object", {}).get("sha") != sha:
                results.append({"pr": number, "merge_sha": sha, "status": "blocked", "reason": "merge_no_longer_default_head"})
                continue  # Old markers must not roll newer deployments back to old merges during recovery.
        driver = host.module("local_deployment_driver", host.ROOT / "integration/deploy.py")
        outcome = driver.reconcile(policy["github"], sha, deploy, invocation.dirs.state)
        results.append({"pr": number, "merge_sha": sha, **outcome})
    return results


def run(policy, host, *, force=False, interval_hours=6):
    if policy.get("mode") != "maintain":
        raise ValueError("Maintenance mode is not explicitly enabled for this repository")
    from baton import initialization, scan, session
    from baton.bootstrap import main as baton_main
    from baton.config import load
    info = remote_info(policy, host)
    config_path = host.CONFIG / "publish-baton.toml"
    config = load(config_path)
    invocation = session.create(config, repo=policy["id"])
    if invocation.repo.owner.lower() != info["publisher"].lower():
        raise ValueError("Publication owner differs from the actual GitHub actor; owner authorization cannot be fabricated")
    initialization.prepare(config)
    session.bind(invocation)
    path = invocation.dirs.state / "remote-scan.json"
    host.write_text(invocation.dirs.ctx / "maintenance-scope.md",
        "Maintain only the canonical GitHub default branch in this task; never read or modify the original workspace. Allowed paths: \n"
        + "\n".join("- " + name for name in policy["allowed_paths"])
        + "\nPrefer adding regression cases to the frozen test files: " + ", ".join(name for cmd in policy["validation"]["commands"] for name in cmd.get("test_files", []))
        + "\nDo not modify CI, hooks, instructions, credentials, deployment, database migrations, or permissions. Never force-push."
        "\nThe host validates frozen argv in an offline sandbox, then owns push and PR creation. The model has no GitHub permissions."
        "\nThe model environment has no project dependencies or network. Do not install packages, run networked tests, or search outside scope for .venv; "
        "Explain suggested tests and explicitly identify unrun checks; the host supplies actual results. Preserve the genuine commit identity without AI attribution.\n")
    receipt = json.loads(path.read_text()) if path.exists() else {}
    if receipt.get("status") == "blocked" or (invocation.dirs.state / "local-permission-block.json").exists():
        return {"repository": policy["id"], "status": "blocked", "attempted": False, "reason": "A permission denial already exists; task frozen"}
    deployments = deployment_results(policy, invocation, receipt.get("issue"), host)
    if receipt.get("issue"):
        host.write_text(invocation.dirs.ctx / "local-instructions.md", host.instruction_context(policy))
        live_issue = gh_json(host, "issue", "view", str(receipt["issue"]), "--repo", info["nameWithOwner"], "--json", "state")
        if live_issue.get("state") == "CLOSED":
            receipt["last_closed_issue"] = receipt.pop("issue")
            if "filing_intent" in receipt:
                receipt["completed_filing_intent"] = receipt.pop("filing_intent")
            receipt.pop("draft", None)
            host.write_json(path, receipt)
            return {"repository": policy["id"], "status": "issue_closed", "issue": receipt["last_closed_issue"], "deployments": deployments}
        if live_issue.get("state") != "OPEN":
            raise RuntimeError("Actual maintenance issue state cannot be confirmed; do not execute this round")
    if not receipt.get("issue") and not receipt.get("filing_intent"):
        head = prepare_clone(policy, invocation, host, info)
        instructions = host.instruction_context(policy)
        context = invocation.dirs.ctx / "local-instructions.md"
        same_input = (receipt.get("head") == head and receipt.get("status") == "reviewed"
                      and context.exists() and context.read_text() == instructions)
        pending_draft = same_input and receipt.get("source_kind") == "remote-default" and receipt.get("draft")
        if not pending_draft:
            if not force and same_input and time.time() - receipt.get("time", 0) < interval_hours * 3600:
                return {"repository": policy["id"], "status": "unchanged_recently_reviewed", "deployments": deployments}
            host.write_text(context, instructions)
            areas = policy.get("scan_areas") or ["."]
            index = int(receipt.get("next_area", 0)) % len(areas)
            outcome, draft = scan.scan_area(invocation, index, areas[index])
            receipt = {"source_kind": "remote-default", "head": head, "outcome": outcome, "draft": draft,
                       "time": time.time(), "next_area": index + 1, "status": "failed"}
            if outcome and "permission_denied" in outcome:
                receipt["status"] = "blocked"
            elif outcome and (outcome.startswith("SCAN: none") or (outcome.startswith("SCAN: found") and draft)):
                receipt["status"] = "reviewed"
            host.write_json(path, receipt)
            if not draft or receipt["status"] != "reviewed":
                return {"repository": policy["id"], "deployments": deployments, **receipt}
    issue = file_finding(policy, invocation, receipt, path, host, info)
    # Use the existing scheduled child to preserve dependency gates and recover open PRs, not a forced manual issue that skips blockers.
    code = baton_main(["--config", str(config_path), "--repo", policy["id"], "--serve-child", "--issue", issue])
    session.bind(invocation)
    deployments = deployment_results(policy, invocation, issue, host)
    status = "maintenance_tick_finished" if code == 0 else "waiting" if code in (75, 80, 81) else "failed"
    return {"repository": policy["id"], "status": status,
            "issue": issue, "tick_returncode": code, "deployments": deployments}
