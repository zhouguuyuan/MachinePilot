"""Administrator installation: copy to a root-owned fixed program before execution; timers never reference user source."""
import os
import stat
import subprocess
from pathlib import Path

from . import config
from .runner import system_install_state


def admin_command(argv, *, timeout=120):
    # Fixed administrator entry points stay in the original terminal session to use sudo TTY authentication caching.
    # Run only fixed commands listed in this module; the root maintenance program also bounds output and subcommand timeouts.
    try:
        result = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=timeout, start_new_session=False,
                                env={**os.environ, 'LC_ALL': 'C.UTF-8'})
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('Administrator operation timed out; outcome unknown. Inspect native state without automatically retrying reclamation') from exc
    return {'returncode': result.returncode, 'output': result.stdout[-16000:],
            'output_truncated': len(result.stdout) > 16000}

TARGET = Path('/usr/local/libexec/t-c-system')


def auth_status():
    auth = admin_command(['/usr/bin/sudo', '-n', '/usr/bin/true'])
    if auth['returncode']:
        return {'status': 'needs_admin', 'executed': False,
                'next': 'A real interactive terminal is required. Run sudo -v there, then mach clean system-install. Without a TTY, open scripts/system-terminal.sh.',
                'error': auth['output']}
    return None


def copy_program():
    if TARGET.exists() or TARGET.is_symlink():
        s = TARGET.lstat()
        if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
            raise RuntimeError('Fixed program target is not a root-owned regular file without group/world write permission; unchanged')
        contents = TARGET.read_text()
        # Retain the original installed-program marker for upgrade compatibility.
        if not any(marker in contents for marker in (
                'Administrator-installed fixed maintenance program', '管理员安装的固定维护程序')):
            raise RuntimeError('Fixed program target is not owned by T-C; unchanged')
    source = config.ROOT / 'scripts/system-maintenance.py'
    for argv in (
        ['/usr/bin/sudo', '-n', '/usr/bin/install', '-d', '-o', 'root', '-g', 'root', '-m', '0755', '/usr/local/libexec'],
        ['/usr/bin/sudo', '-n', '/usr/bin/install', '-o', 'root', '-g', 'root', '-m', '0755', str(source), str(TARGET)],
    ):
        r = admin_command(argv)
        if r['returncode']:
            raise RuntimeError(r['output'])


def install():
    auth = auth_status()
    if auth:
        return auth
    existing = system_install_state()
    if existing is not False:
        return {'status': 'unverified', 'executed': False,
                'next': 'Configuration is installed or installation state is unreadable; never repeat initial reclamation. Run mach clean system-finish in this real terminal.'}
    copy_program()
    r = admin_command(['/usr/bin/sudo', '-n', str(TARGET), '--install'])
    if r['returncode']:
        raise RuntimeError(r['output'])
    reclaim = admin_command(['/usr/bin/sudo', '-n', str(TARGET), '--reclaim'], timeout=1800)
    if reclaim['returncode']:
        raise RuntimeError('System configuration installed, but reclamation failed: ' + reclaim['output'])
    return {'status': 'success', 'result': reclaim}


def finish():
    """After authentication, repair metadata permissions and run fixed read-only inventory without repeating initial reclamation."""
    auth = auth_status()
    if auth:
        return auth
    copy_program()
    results = {}
    for action in ('repair-status', 'inventory', 'status'):
        r = admin_command(['/usr/bin/sudo', '-n', str(TARGET), '--' + action], timeout=600)
        results[action] = r
        if r['returncode']:
            return {'status': 'degraded', 'failed_action': action, 'results': results, 'reclaim_repeated': False}
    return {'status': 'success', 'results': results, 'reclaim_repeated': False}
