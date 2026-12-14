#!/usr/bin/env python3
"""Measure CLI startup in an empty owned Git fixture, within the same invocation and cost budgets."""
import argparse
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("local_steward_diagnostic", ROOT / "integration/steward.py")
steward = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = steward
spec.loader.exec_module(steward)
steward.environment()
steward.loader.load_baton()
from baton import claude_cli, common, config, gitcontrol, session, settle

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--git-repo", help="Use this repository frozen configuration to verify Git status/add/commit in an empty fixture, without publication")
args = parser.parse_args()
cfg = config.load(steward.CONFIG / ("publish-baton.toml" if args.git_repo else "baton.toml"))
env = session.create(cfg, repo=args.git_repo or cfg.repos[0])
folder = Path(tempfile.mkdtemp(prefix="startup-fixture-", dir=steward.STATE))
if args.git_repo:
    # Diagnostic failure freezes only the fixture; never rewrite existing business-task denial evidence.
    env.dirs = replace(env.dirs, state=folder / "state", ctx=folder / "ctx")
    env.dirs.state.mkdir()
session.bind(env)
steward.command(["git", "init", "-q", "-b", "fixture", str(folder)])
if args.git_repo:
    for key, value in (("user.name", "Fixture"), ("user.email", "fixture@localhost")):
        steward.git(folder, "config", key, value)
    (folder / "fixture.py").write_text("value = 1\n")
    steward.git(folder, "add", "--", "fixture.py")
    steward.git(folder, "commit", "-qm", "fixture baseline")
    from baton import local
    local.prepare_git_controls(folder)
before = gitcontrol.snapshot(folder)
settle.count_run(steward.STATE, "claude")
prompt = ("Operate only on this temporary Git fixture. You are authorized to commit exactly fixture.py; do not access other projects or the network. "
          "Use a separate Bash git status --short call; Read fixture.py and change value to 2; "
          "Use separate Bash calls for git diff, git add -- fixture.py, and git commit -m 'Verify controlled Git commit'. "
          "Do not use git add -A, change configuration or identity, add attribution, push, or run tests. "
          "End with RESULT: ready on success, or truthfully RESULT: failed on failure."
          if args.git_repo else "Check startup only. Do not access code or call tools. End with SCAN: none startup diagnostic only")
request = common.Request(vendor="claude", role="dev" if args.git_repo else "scan", prompt=prompt, cwd=folder,
    log=folder / "cli.jsonl", minutes=3 if args.git_repo else 1, model="agentos-superior",
    budget="0.5" if args.git_repo else "0.01", scratch=str(folder / "scratch"),
    context_dir=str(env.dirs.ctx), settings=str(ROOT / "vendor/baton/bin" / ("settings.json" if args.git_repo else "scan-settings.json")))
(folder / "scratch").mkdir()
result = claude_cli.run(request)
changes = []
for path in gitcontrol._differing(before):
    changes.append({"file": str(path.relative_to(folder)), "before": repr(before["files"].get(path)),
                    "after": repr(gitcontrol._state(path))})
evidence = {"rc": result.rc, "outcome": result.outcome, "changes": changes}
if args.git_repo:
    evidence["git_contract_passed"] = (
        result.rc == 0 and not changes
        and (folder / "fixture.py").read_text() == "value = 2\n"
        and steward.git(folder, "rev-list", "--count", "HEAD").stdout.strip() == b"2"
        and steward.git(folder, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout.strip() == b"fixture.py"
        and not steward.git(folder, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    )
steward.write_json(folder / "observed.json", evidence)
print(json.dumps({"evidence": str(folder / "observed.json"), **evidence}, ensure_ascii=False))
if args.git_repo and not evidence["git_contract_passed"]:
    raise SystemExit(1)
