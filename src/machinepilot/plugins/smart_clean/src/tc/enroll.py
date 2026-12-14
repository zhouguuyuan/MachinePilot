"""Offline enrollment recognition and an optional JSON advisor. Model suggestions never authorize deletion."""
import collections
import json
import os
import subprocess
import time
from pathlib import Path

from . import config
from .engine import Blocked


def inspect(root):
    root = Path(root).expanduser().absolute()
    if not root.is_dir() or root.resolve() != root:
        raise ValueError('Requires an existing exact directory without ancestor symlinks')
    if not root.is_relative_to(config.HOME) or root == config.HOME:
        raise ValueError('Enroll only exact directories inside the current user HOME')
    counts = collections.Counter()
    ages = collections.Counter()
    total = 0
    seen = set()
    deadline = time.monotonic() + 15
    scanned = 0
    truncated = False
    for base, dirs, files in os.walk(root, followlinks=False):
        depth = len(Path(base).relative_to(root).parts)
        dirs[:] = [x for x in dirs if x not in {'.git', '.ssh', '.gnupg', 'secret', 'memory', 'LocalHistory'}]
        if depth >= 3:
            dirs.clear()
        for name in files:
            if scanned >= 10000 or time.monotonic() > deadline:
                truncated = True
                break
            p = Path(base) / name
            s = p.lstat()
            if p.is_symlink():
                continue
            scanned += 1
            counts[p.suffix[:20] or '(no extension)'] += 1
            days = (time.time() - s.st_mtime) / 86400
            ages['<7d' if days < 7 else '7-29d' if days < 30 else '30d+'] += 1
            if (s.st_dev, s.st_ino) not in seen:
                total += s.st_blocks * 512
                seen.add((s.st_dev, s.st_ino))
        if truncated:
            break
    p = {'id': 'folder-' + str(int(time.time() * 1000)), 'name': root.name,
         'kind': 'directory', 'root': str(root), 'enabled': False,
         'retention_days': 14, 'interval_hours': 24, 'exclude': [],
         'origin': 'Offline directory-rule recognition without reading file contents'}
    decision = 'review_required'
    if root == config.HOME / '.claude/projects':
        p.update(id='claude-sessions', name='Expired Claude sessions', kind='claude_sessions', min_keep=3)
        decision = 'recognized'
    elif root == config.HOME / '.claude/AgentOS/tmp':
        p.update(id='claude-outputs', name='Temporary Claude task output', kind='claude_outputs', retention_days=7)
        decision = 'recognized'
    elif root in {config.HOME / '.cache/uv', config.HOME / '.cache/pip', config.HOME / '.npm/_cacache'}:
        action = 'npm' if root.name == '_cacache' else root.name
        p.update(id=action + '-cache', name=action + ' Official cache', kind='package_cache', action=action,
                 interval_hours=168)
        decision = 'recognized'
    elif root.name.lower() in {'log', 'logs', 'tmp', 'temp', 'jcef_cache', 'thumbnails'} or root.parent.name == 'codex-runtimes':
        decision = 'recognized'
    # Specialized directories must never silently degrade into generic directory policies.
    try:
        config.validate_policy(p)
    except ValueError as exc:
        return {'decision': 'blocked', 'error': str(exc), 'facts': {'files_sampled': scanned}}
    facts = {'files_sampled': scanned, 'sample_allocated_bytes': total, 'age_buckets': dict(ages),
             'extensions': dict(counts.most_common(30)), 'truncated': truncated,
             'max_depth': 3, 'content_read': False}
    return {'decision': decision, 'facts': facts, 'proposal': p}


def advisor(report, argv):
    if not argv or not isinstance(argv, list) or not all(isinstance(x, str) for x in argv) or not Path(argv[0]).is_absolute():
        raise ValueError('Advisor requires explicit argv with an absolute executable path, without a shell')
    request = {'version': 1, 'facts': report['facts'],
               'allowed_kinds': ['directory'],
               'instruction': 'Return exactly one disabled T-C policy JSON object. root must be __ROOT__. Do not include commands or code, or expand scope.',
               'policy_schema': config.schema()['properties']['policies']['items']}
    # Never send local absolute roots, directory names, file contents, or credentials. Only an explicit manual user choice invokes the advisor, never scheduling.
    # The local offline advisor has no HOME, network, or host-writable directories, and receives no cleanup execution permission.
    from .runner import command
    sandbox = ['/usr/bin/bwrap', '--unshare-all', '--die-with-parent', '--new-session',
               '--ro-bind', '/usr', '/usr', '--ro-bind', '/lib', '/lib',
               '--ro-bind', '/lib64', '/lib64', '--symlink', 'usr/bin', '/bin',
               '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
               '--clearenv', '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', '/tmp',
               '--ro-bind', argv[0], '/advisor', '--chdir', '/tmp', '/advisor', *argv[1:]]
    result = command(sandbox, input_text=json.dumps(request, ensure_ascii=False), timeout=60)
    if result['returncode']:
        raise Blocked('Advisor sandbox execution failed; directory remains pending review: ' + result['output'])
    if result['output_truncated']:
        raise ValueError('Advisor output exceeds 16 KiB')
    p = config.parse(result['output'])
    return accept_proposal(p, report['proposal']['root'])


def accept_proposal(p, root):
    if not isinstance(p, dict) or p.get('enabled') is not False:
        raise ValueError('Advisor and imported proposals must be explicitly disabled and cannot enable themselves')
    if p.get('root') not in {'__ROOT__', str(root)}:
        raise ValueError('Proposal changed the caller-selected root directory')
    if p.get('kind') != 'directory':
        raise ValueError('Advisor can suggest ordinary directories only; specialized types require built-in enrollment rules')
    proposed = dict(p, root=str(root))
    config.validate_policy(proposed)
    return proposed
