"""Generate systemd user units only, without installing or enabling them."""
import os
import sys
from pathlib import Path

from .config import ConfigError, Paths, validate_resource


def _quote(value, *, executable=False):
    value = str(value)
    if any(ord(char) < 32 for char in value):
        raise ConfigError("Unit parameters must not contain control characters")
    value = value.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    if executable:
        value = value.replace("$", "$$")
    return '"' + value + '"'


def render(resource, home, output_dir, python_executable=None):
    validate_resource(resource)
    if resource["backend"] != "native" or resource["schedule"]["owner"] != "machinepilot":
        raise ConfigError("Externally managed resource already has a schedule owner; duplicate timers are forbidden")
    if not resource["enabled"]:
        raise ConfigError("Resource is disabled; automatic execution units cannot be generated")
    permission = "trash" if resource["plugin"] == "clean" else "ai"
    if not resource["authorization"][permission] or (permission == "ai" and not resource["runtime"]):
        raise ConfigError("Resource execution authorization or Runtime is missing")
    executable = python_executable or sys.executable
    if not Path(executable).is_absolute():
        raise ConfigError("Python executable must be an absolute path")
    entry = Path(__file__).resolve().parents[2] / "machinepilot.py"
    argv = [executable, "-I"]
    argv += [str(entry)] if entry.is_file() else ["-m", "machinepilot"]
    if home is not None:
        argv += ["--home", str(Path(home).absolute())]
    argv += ["run", resource["id"], "--apply"]
    name = "machinepilot-" + resource["id"]
    environment = ""
    if home is None:
        paths = Paths.resolve()
        environment = ("Environment=" + _quote("XDG_CONFIG_HOME=" + str(paths.config.parent)) + "\n"
                       + "Environment=" + _quote("XDG_STATE_HOME=" + str(paths.state.parent)) + "\n")
    service = ("[Unit]\nDescription=MachinePilot " + resource["id"] + "\n\n[Service]\nType=oneshot\n"
               + "UMask=0077\nNoNewPrivileges=yes\n" + environment
               + "ExecStart=" + " ".join(_quote(arg, executable=True) for arg in argv) + "\n"
               + "TimeoutStartSec=35min\nKillMode=control-group\n")
    interval = resource["schedule"]["interval_hours"]
    timer = ("[Unit]\nDescription=MachinePilot timer " + resource["id"]
             + f"\n\n[Timer]\nOnBootSec=5min\nOnUnitActiveSec={interval:g}h\nUnit={name}.service\n"
             + "\n[Install]\nWantedBy=timers.target\n")
    output_dir = Path(output_dir).expanduser().absolute()
    if output_dir.resolve() != output_dir:
        raise ConfigError("Output directory must not contain symlinks")
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    created = []
    try:
        for suffix, content in (("service", service), ("timer", timer)):
            path = output_dir / f"{name}.{suffix}"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            created.append(path)
            with os.fdopen(fd, "w") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
    except BaseException:
        for path in created:
            path.unlink()
        raise
    return {"status": "success", "files": list(map(str, created)), "installed": False, "enabled": False,
            "missed_run": "Run once five minutes after boot; do not replay historical intervals missed during suspension", "note": "Rendered only; not installed, enabled, or executed"}
