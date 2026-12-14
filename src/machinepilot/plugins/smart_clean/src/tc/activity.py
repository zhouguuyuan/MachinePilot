"""Read-only host activity probes -> fresh metadata -> restricted executor, without reading file contents."""
import os
import stat
import time

from . import config
from .engine import Blocked, ide_running, scan_live_references


def produce():
    path = config.STATE / 'activity.json'
    # Clear old snapshots so consumers cannot mistake them for current results after a failure.
    path.unlink(missing_ok=True)
    context = scan_live_references()
    # Retain only necessary process names and IDE markers, never full argv or possible credentials.
    commands = [(comm, 'pycharm' if ide_running({'commands': [(comm, cmd)]}) else '')
                for comm, cmd in context['commands']]
    config.atomic_json(path, {'at': time.time(), 'uid': os.getuid(), 'refs': sorted(context['refs']),
                              'sessions': sorted(context['sessions']), 'commands': commands})
    return {'status': 'success', 'references': len(context['refs'])}


def consume():
    from .runner import command
    r = command(['/usr/bin/systemctl', '--user', 'start', '--wait', 'mach-clean-activity.service'], timeout=20)
    if r['returncode']:
        raise Blocked('Read-only host activity preflight failed; preserve: ' + r['output'])
    path = config.STATE / 'activity.json'
    s = path.lstat()
    if path.is_symlink() or s.st_uid != os.getuid() or not stat.S_ISREG(s.st_mode) or s.st_mode & 0o077:
        raise Blocked('Activity snapshot identity or permissions do not match')
    value = config.parse(path.read_text())
    age = time.time() - value['at']
    if value['uid'] != os.getuid() or not 0 <= age <= 2:
        raise Blocked('Activity snapshot expired or has the wrong identity; nothing deleted')
    return {'refs': set(value['refs']), 'sessions': set(value['sessions']), 'commands': value['commands']}
