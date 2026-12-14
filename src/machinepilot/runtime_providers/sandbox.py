"""Secondary Harness isolation: without content permission, do not inherit source mounts from the resource worker."""
import os
from pathlib import Path
import shutil
import sys

from machinepilot.config import ConfigError


def command(argv, workspace, request, *, network=False):
    executable=shutil.which(argv[0])
    if not shutil.which('bwrap') or not executable:
        raise ConfigError('bwrap or the selected Runtime executable is missing; no fallback to host execution')
    sandbox=['bwrap','--die-with-parent','--unshare-pid','--unshare-ipc','--unshare-uts','--new-session']
    if not network:sandbox+=['--unshare-net']
    for value in ('/usr','/bin','/lib','/lib64','/etc/ssl','/etc/ca-certificates','/etc/passwd','/etc/group','/etc/nsswitch.conf'):
        if Path(value).exists():sandbox+=['--ro-bind',value,value]
    if network and Path('/etc/resolv.conf').exists():sandbox+=['--ro-bind','/etc/resolv.conf','/etc/resolv.conf']
    sandbox+=['--proc','/proc','--dev','/dev','--tmpfs','/tmp','--dir','/tmp/home','--setenv','HOME','/tmp/home']
    prefix=Path(sys.prefix)
    if prefix!=Path('/usr'):sandbox+=['--ro-bind',str(prefix),str(prefix)]
    target=Path(executable).resolve()
    shared=(Path('/usr'),Path('/bin'),Path('/lib'),Path('/lib64'),prefix)
    if not any(Path(executable).is_relative_to(root) for root in shared):
        sandbox+=['--ro-bind',str(target),executable]
    if not any(target.is_relative_to(root) for root in shared):
        sandbox+=['--ro-bind',str(target),str(target)]
    if target.suffix in {'.js','.mjs'}:
        package=target.parent.parent
        sandbox+=['--ro-bind',str(package),str(package)]
    # An explicitly selected external script is Runtime code, not implicit content permission for managed resources.
    for value in argv[1:]:
        path=Path(value)
        if path.is_absolute() and path.suffix in {'.py','.js','.mjs'} and path.is_file():
            if path.resolve()!=path:raise ConfigError('Runtime script path must not contain symlinks')
            sandbox+=['--ro-bind',str(path),str(path)]
    if request.allow_content and request.read_paths:
        raise ConfigError('Context-based CLI Harnesses do not mount resource contents; select MicroAgent for controlled file tools')
    sandbox+=['--bind',str(workspace),str(workspace),'--chdir',str(workspace)]
    return [*sandbox,'--',*argv]
