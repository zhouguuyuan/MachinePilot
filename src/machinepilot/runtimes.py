"""Consume only host-provided JSON; external commands are trusted local code, not a sandbox."""
import json
import math
import os
import shutil
from pathlib import Path

from .config import ConfigError, fields, parse_json, validate_runtime
from .process import run_process


RESULT_FIELDS = {"output", "provider", "model", "usage", "cost_usd"}


def _result(reply):
    fields(reply, RESULT_FIELDS, {"output"})
    if not isinstance(reply["output"], dict):
        raise ConfigError("Runtime output must be a JSON object")
    for key in ("provider", "model"):
        if reply.get(key) is not None and not isinstance(reply[key], str):
            raise ConfigError(f"Runtime {key} must be a string or null")
    if reply.get("usage") is not None and not isinstance(reply["usage"], dict):
        raise ConfigError("Runtime usage must be an object or null")
    cost = reply.get("cost_usd")
    if cost is not None and (type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0):
        raise ConfigError("Runtime cost_usd must be a nonnegative finite number or null")
    return {key: reply.get(key) for key in RESULT_FIELDS}


def run_runtime(runtime_config, request, workspace):
    validate_runtime(runtime_config)
    fields(request, {"task", "context", "output_schema"}, {"task", "context", "output_schema"})
    if not isinstance(request["task"], str) or not isinstance(request["context"], dict) or not isinstance(request["output_schema"], dict):
        raise ConfigError("Runtime requests require a task string, context object, and output_schema object")
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = dict(os.environ)
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_PARENT_SESSION"):
        env.pop(name, None)
    # The process lacks original-repository tools; model network calls may still send data externally and require explicit caller authorization.
    if runtime_config["kind"] == "external":
        argv = list(runtime_config["argv"])
    else:
        executable = shutil.which("claude")
        if not executable:
            raise RuntimeError("Claude Code is not installed; configure an external Runtime or use an offline policy")
        argv = [executable, "-p", "--output-format", "json", "--json-schema",
                json.dumps(request["output_schema"], ensure_ascii=False), "--tools", "",
                "--disable-slash-commands", "--strict-mcp-config", "--mcp-config", "{}",
                "--safe-mode", "--no-session-persistence", "--permission-mode", "dontAsk"]
        if runtime_config.get("model"):
            argv += ["--model", runtime_config["model"]]
    result = run_process(argv, input_text=json.dumps(request, ensure_ascii=False, allow_nan=False),
                         cwd=workspace, env=env, timeout=runtime_config.get("timeout_seconds", 60),
                         max_output_bytes=runtime_config.get("max_output_bytes", 1024 * 1024))
    if result["returncode"]:
        # Never copy possible credentials or complete input from external-program output into the terminal or database.
        raise RuntimeError(f"Runtime failed (exit code {result['returncode']}); no replay. Check the selected program and authentication")
    try:
        envelope = parse_json(result["stdout"])
    except (ValueError, UnicodeError) as error:
        raise ConfigError("Runtime did not return one valid JSON result; partial output is not used") from error
    if runtime_config["kind"] == "external":
        return _result(envelope)
    if not isinstance(envelope, dict) or envelope.get("subtype") != "success" or envelope.get("is_error") is not False:
        raise RuntimeError("Claude Code did not return explicit success/is_error=false; completion is unconfirmed")
    if envelope.get("permission_denials"):
        raise RuntimeError("Claude Code reported a permission denial; do not replay or switch models")
    if "structured_output" not in envelope:
        raise RuntimeError("Claude Code lacks structured_output; it may have refused, exceeded budget, or not completed")
    # Configured model indicates only the request, never evidence of the actual served model.
    return _result({"output": envelope["structured_output"], "provider": envelope.get("provider"),
                    "model": envelope.get("model"), "usage": envelope.get("usage"),
                    "cost_usd": envelope.get("total_cost_usd")})
