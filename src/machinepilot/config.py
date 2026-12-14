"""Configuration files are the sole source of resources, policies, and authorization."""
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    pass


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ConfigError(f"Duplicate JSON field: {key}")
        result[key] = value
    return result


def parse_json(text):
    def invalid(value):
        raise ConfigError(f"Invalid JSON number: {value}")
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=invalid)


def read_json(path, limit=2 * 1024 * 1024):
    with Path(path).open("rb") as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ConfigError(f"JSON file exceeds {limit} bytes: {path}")
    return parse_json(content.decode("utf-8"))


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@dataclass(frozen=True)
class Paths:
    config: Path
    state: Path
    home: Path | None = None

    @classmethod
    def resolve(cls, home=None):
        if home:
            root = Path(home).expanduser().absolute()
            if root.resolve() != root:
                raise ConfigError("--home must not contain symlinks")
            return cls(root / "config", root / "state", root)
        return cls(Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "machinepilot",
                   Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "machinepilot")

    @property
    def registry(self):
        return self.config / "registry.json"


def fields(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise ConfigError(f"Invalid object fields; allowed {sorted(allowed)}, required {sorted(required)}")


def number(value, name, minimum, maximum):
    if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be a finite number from {minimum} to {maximum}")


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", value):
        raise ConfigError("id must start with a lowercase letter and contain only letters, digits, or hyphens, up to 64 characters")
    return value


def text(value, name="string"):
    if not isinstance(value, str) or not value or len(value) > 4096 or any(ord(c) < 32 for c in value):
        raise ConfigError(f"{name} is empty, too long, or contains control characters")
    return value


def patterns(value, name):
    if not isinstance(value, list) or not value or len(value) > 100:
        raise ConfigError(f"{name} requires 1 to 100 items")
    for item in value:
        text(item, name)
        if Path(item).is_absolute() or ".." in Path(item).parts:
            raise ConfigError(f"{name} must use paths relative to and within the root")


PROTECTED_PARTS = {".git", ".ssh", ".gnupg", ".aws", ".claude", ".venv", "venv", "secrets", "secret", "memory", "backups", "backup"}


def native_path(path, plugin):
    root = Path(text(path, "Resource path")).expanduser()
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise ConfigError("Resource must be an existing absolute directory without symlinks")
    if root == Path.home() or root in Path.home().parents or len(root.parts) < 3:
        raise ConfigError("Managing the filesystem root or entire HOME is forbidden")
    if plugin == "clean":
        if PROTECTED_PARTS.intersection(root.parts) or str(root).startswith(("/etc/", "/usr/", "/var/", "/proc/", "/sys/", "/dev/")):
            raise ConfigError("This directory is protected")
        if root.name in {"Documents", "Downloads", "Desktop", "PycharmProjects", "toolbox", ".config", ".local", ".cache"}:
            raise ConfigError("Cleanup scope is too broad; choose a specific temporary subdirectory")
        if any((root / marker).exists() for marker in (".git", "pyproject.toml", "package.json", "CLAUDE.md")):
            raise ConfigError("A project root cannot be cleaned as an ordinary temporary directory")
    return root


def default_policy(plugin):
    if plugin == "clean":
        return {"retention_days": 14, "include": ["**"], "exclude": [], "max_files": 10000,
                "max_bytes": 512 * 1024 * 1024, "scan_seconds": 10}
    return {"scope": ["."], "max_bytes": 256 * 1024}


def validate_policy(plugin, policy):
    defaults = default_policy(plugin)
    fields(policy, defaults, defaults)
    if plugin == "clean":
        number(policy["retention_days"], "retention_days", 0, 3650)
        patterns(policy["include"], "include")
        if policy["exclude"]:
            patterns(policy["exclude"], "exclude")
        elif policy["exclude"] != []:
            raise ConfigError("exclude must be an array")
        for key, maximum in (("max_files", 100000), ("max_bytes", 10 * 1024**3)):
            if type(policy[key]) is not int:
                raise ConfigError(f"{key} must be an integer")
            number(policy[key], key, 1, maximum)
        number(policy["scan_seconds"], "scan_seconds", 0.01, 120)
    else:
        patterns(policy["scope"], "scope")
        if type(policy["max_bytes"]) is not int:
            raise ConfigError("max_bytes must be an integer")
        number(policy["max_bytes"], "max_bytes", 1, 8 * 1024**2)
    return policy


def validate_runtime(runtime):
    fields(runtime, {"kind", "argv", "timeout_seconds", "max_output_bytes", "model"}, {"kind"})
    if runtime["kind"] not in ("external", "claude"):
        raise ConfigError("Runtime kind supports only external or claude")
    if runtime["kind"] == "external":
        argv = runtime.get("argv")
        if not isinstance(argv, list) or not argv or len(argv) > 50:
            raise ConfigError("External Runtime requires an argv array")
        for arg in argv:
            text(arg, "argv")
        if not Path(argv[0]).is_absolute():
            raise ConfigError("Runtime executable must be an absolute path; execution does not use a shell")
    elif "argv" in runtime:
        raise ConfigError("Claude Runtime does not accept arbitrary argv")
    number(runtime.get("timeout_seconds", 60), "timeout_seconds", 0.01, 1800)
    limit = runtime.get("max_output_bytes", 1024 * 1024)
    if type(limit) is not int:
        raise ConfigError("max_output_bytes must be an integer")
    number(limit, "max_output_bytes", 1024, 8 * 1024**2)
    if "model" in runtime:
        text(runtime["model"], "model")


def validate_resource(resource):
    required = {"id", "plugin", "backend", "path", "enabled", "authorization", "policy", "runtime", "schedule", "source"}
    fields(resource, required, required)
    identifier(resource["id"])
    if resource["plugin"] not in ("clean", "git") or resource["backend"] not in ("native", "tc", "tg"):
        raise ConfigError("Unsupported plugin or backend")
    if (resource["backend"] == "tc" and resource["plugin"] != "clean") or (resource["backend"] == "tg" and resource["plugin"] != "git"):
        raise ConfigError("Plugin and backend do not match")
    if type(resource["enabled"]) is not bool:
        raise ConfigError("enabled must be a boolean")
    auth = resource["authorization"]
    fields(auth, {"trash", "ai"}, {"trash", "ai"})
    if any(type(x) is not bool for x in auth.values()):
        raise ConfigError("Authorization must be a boolean")
    fields(resource["schedule"], {"owner", "interval_hours"}, {"owner", "interval_hours"})
    if resource["schedule"]["owner"] not in ("machinepilot", "external"):
        raise ConfigError("Unknown schedule owner")
    number(resource["schedule"]["interval_hours"], "interval_hours", 1, 8760)
    if resource["runtime"] is not None:
        identifier(resource["runtime"])
    if resource["backend"] == "native":
        native_path(resource["path"], resource["plugin"])
        validate_policy(resource["plugin"], resource["policy"])
        if resource["source"] is not None:
            raise ConfigError("Native resources do not accept an external source")
    else:
        if resource["path"] is not None:
            text(resource["path"], "Legacy resource path")
        source = resource["source"]
        fields(source, {"file", "id", "tool"}, {"file", "id"})
        for key, value in source.items():
            text(value, f"source.{key}")
        if not Path(source["file"]).is_absolute():
            raise ConfigError("Imported configuration must use absolute paths")
        if source.get("tool") and not Path(source["tool"]).is_absolute():
            raise ConfigError("Legacy tool path must be absolute")
        if resource["schedule"]["owner"] != "external" or auth != {"trash": False, "ai": False}:
            raise ConfigError("Legacy resources remain externally managed; platform execution permission and duplicate scheduling are forbidden")
        if not isinstance(resource["policy"], dict):
            raise ConfigError("Legacy policy must be an object")
    return resource


def empty_registry():
    return {"version": 1, "resources": [], "runtimes": {}}


def validate_registry(data):
    fields(data, {"version", "resources", "runtimes"}, {"version", "resources", "runtimes"})
    if type(data["version"]) is not int or data["version"] != 1 or not isinstance(data["resources"], list) or len(data["resources"]) > 200:
        raise ConfigError("Requires version=1 and at most 200 resources")
    if not isinstance(data["runtimes"], dict):
        raise ConfigError("runtimes must be an object")
    for name, runtime in data["runtimes"].items():
        identifier(name)
        validate_runtime(runtime)
    ids = set()
    for resource in data["resources"]:
        validate_resource(resource)
        if resource["id"] in ids:
            raise ConfigError("Duplicate resource id")
        ids.add(resource["id"])
        if resource["runtime"] is not None and resource["runtime"] not in data["runtimes"]:
            raise ConfigError("Resource references a missing Runtime")
    return data


def load_registry(paths):
    return validate_registry(read_json(paths.registry)) if paths.registry.exists() else empty_registry()


def save_registry(paths, data):
    atomic_json(paths.registry, validate_registry(data))


def find_resource(data, resource_id):
    for resource in data["resources"]:
        if resource["id"] == resource_id:
            return resource
    raise ConfigError(f"Unregistered resource: {resource_id}")
