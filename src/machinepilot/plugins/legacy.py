"""Read-only bridge to legacy tools; never take over scheduling, authentication, or permanent deletion."""
import os
import sys
import tempfile
from pathlib import Path

from ..config import ConfigError, atomic_json, identifier, number, parse_json, read_json, text
from ..process import run_process


def _entries(path, kind):
    data = read_json(path)
    if not isinstance(data, dict):
        raise ConfigError("Legacy configuration root must be an object")
    if kind == "tc" and (type(data.get("version")) is not int or data["version"] != 1):
        raise ConfigError("T-C supports only version=1")
    entries = data.get("policies" if kind == "tc" else "repositories")
    if not isinstance(entries, list) or len(entries) > 200:
        raise ConfigError("Legacy registry requires a policy array with at most 200 items")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ConfigError("Legacy policy must be an object")
        identifier(entry.get("id"))
        if entry["id"] in seen:
            raise ConfigError("Legacy registry contains duplicate IDs")
        seen.add(entry["id"])
        if kind == "tc":
            if type(entry.get("enabled")) is not bool or entry.get("kind") not in ("directory", "claude_sessions", "claude_outputs", "package_cache", "legacy_gc", "system"):
                raise ConfigError("Invalid T-C policy type or enabled value")
            if "root" in entry:
                text(entry["root"], "T-C root")
        else:
            text(entry.get("source"), "T-G source")
            if not isinstance(entry.get("mode"), str):
                raise ConfigError("T-G mode must be a string")
    return data, entries


def _import(path, kind, tool=None):
    path = Path(path).expanduser().absolute()
    data, entries = _entries(path, kind)
    result = []
    for entry in entries:
        target_id = identifier(kind + "-" + entry["id"])
        interval = entry.get("interval_hours", 24) if kind == "tc" else data.get("scan_interval_hours", 6)
        number(interval, "interval_hours", 1, 8760)
        source = {"file": str(path), "id": entry["id"]}
        if tool is not None:
            source["tool"] = str(Path(tool).expanduser().absolute())
        result.append({"id": target_id, "plugin": "clean" if kind == "tc" else "git", "backend": kind,
                       "path": entry.get("root") if kind == "tc" else entry["source"], "enabled": False,
                       "authorization": {"trash": False, "ai": False}, "policy": entry,
                       "runtime": None, "schedule": {"owner": "external", "interval_hours": interval}, "source": source})
    return result


def import_tc(registry_path, tool=None):
    return _import(registry_path, "tc", tool)


def import_tg(policy_path):
    return _import(policy_path, "tg")


def _current(resource):
    _, entries = _entries(resource["source"]["file"], resource["backend"])
    for entry in entries:
        if entry["id"] == resource["source"]["id"]:
            return entry
    raise ConfigError("Original configuration removed this resource; platform execution of the old snapshot stops")


def status(resource, receipt=None):
    current = _current(resource)
    result = {"status": "external", "resource_id": resource["id"], "source_policy": current,
              "source_changed": current != resource["policy"], "schedule_owner": "external",
              "platform_execution_enabled": False, "publication_enabled": False}
    if resource["backend"] == "tc":
        result.update(recoverable=False, note="T-C native cleanup may permanently delete data; its restore does not recover deleted files")
    else:
        result["mode"] = current["mode"]
        result["note"] = "Read existing records only, without steward, authentication, or model calls; source mode does not grant platform write permission"
    if receipt is not None:
        result["receipt"] = read_json(receipt)
        result["receipt_verified_current"] = False
    return result


def _tool(tool):
    path = Path(tool).expanduser().absolute()
    if not path.is_file() or path.resolve() != path:
        raise ConfigError("T-C entry point must be an explicit, existing, symlink-free trusted Python file")
    return path


def _invoke(tool, args, workspace, registry):
    env = dict(os.environ, TC_REGISTRY=str(registry), TC_STATE=str(Path(workspace) / "tc-state"))
    result = run_process([sys.executable, "-I", str(_tool(tool)), *args], cwd=workspace, env=env,
                         timeout=90, max_output_bytes=1024 * 1024)
    try:
        output = parse_json(result["stdout"])
    except ValueError as error:
        raise ConfigError("T-C returned invalid JSON; do not execute or replay cleanup") from error
    return {"returncode": result["returncode"], "output": output}


def inspect_tc(tool, root, state_dir):
    parent = Path(state_dir) / "tc-workspaces"
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=parent) as workspace:
        reply = _invoke(tool, ["enroll", str(root)], workspace, Path(workspace) / "registry.json")
        if reply["returncode"] or not isinstance(reply["output"], dict):
            raise RuntimeError("T-C offline probe failed; no registration, authorization, or model invocation occurred")
        return reply["output"]


def preview_tc(resource, state_dir):
    tool = resource["source"].get("tool")
    if not tool:
        return {"status": "blocked", "reason": "Import omitted --tool; only legacy configuration can be read"}
    policy = _current(resource)
    parent = Path(state_dir) / "tc-workspaces"
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=parent) as workspace:
        registry = Path(workspace) / "registry.json"
        atomic_json(registry, {"version": 1, "policies": [policy]})
        reply = _invoke(tool, ["preview", policy["id"]], workspace, registry)
        output = reply["output"]
        failed = reply["returncode"] != 0
        if isinstance(output, list):
            failed |= any(not isinstance(item, dict) or item.get("status") not in {"success", "managed_native"} for item in output)
        else:
            failed = True
        return {"status": "blocked" if failed else "success", "backend": "tc", "mode": "preview", **reply,
                "recoverable": False, "note": "Invoke native preview only; platform state is temporarily isolated and original registry, state, and timers remain unchanged"}
