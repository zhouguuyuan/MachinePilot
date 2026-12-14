"""Native tool adapters and bounded result records. The scheduler never executes arbitrary registry commands."""
import contextlib
import fcntl
import fnmatch
import json
import os
import shutil
import stat
import subprocess
import signal
import tempfile
import threading
import time
from pathlib import Path

from . import config
from .engine import Blocked, PROTECTED, collect, ide_running, live_references, remove_candidate

LEGACY = {'crypto-maintenance': ('crypto-quant-cleanup.service', 'crypto-quant-cleanup.timer'),
          'crypto-coop': ('crypto-quant-coop-gc.service', 'crypto-quant-coop-gc.timer')}


def command(argv, *, input_text=None, timeout=120):
    # Drain pipes continuously and retain only the last 16 KiB, without storing large domain-tool output in memory or log files.
    tail, total = bytearray(), [0]
    with tempfile.TemporaryFile(dir='/tmp') as source:
        source.write((input_text or '').encode())
        source.seek(0)
        proc = subprocess.Popen(argv, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True, env={**os.environ, 'LC_ALL': 'C.UTF-8'})
        def drain():
            while chunk := proc.stdout.read(65536):
                total[0] += len(chunk)
                tail.extend(chunk)
                del tail[:-16000]
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            reader.join(timeout=5)
            raise
        reader.join(timeout=5)
        if reader.is_alive():
            os.killpg(proc.pid, signal.SIGKILL)
            reader.join(timeout=5)
            raise Blocked('Child processes still hold output pipes after the command exited')
        proc.stdout.close()
    return {'returncode': rc, 'output': tail.decode(errors='replace'),
            'output_truncated': total[0] > 16000}


@contextlib.contextmanager
def exclusive():
    config.STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (config.STATE / 'run.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Blocked('Cleanup or preview is already running; do not reenter') from exc
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def state():
    p = config.STATE / 'results.json'
    return config.parse(p.read_text()) if p.exists() else {'latest': {}, 'history': [], 'enabled_since': {}}


def record(result):
    data = state()
    data['latest'][result['id']] = result
    if result.get('mode') == 'apply':
        data.setdefault('last_apply', {})[result['id']] = result['at']
    data['history'] = (data['history'] + [result])[-100:]
    config.atomic_json(config.STATE / 'results.json', data)


def quote(path):
    return json.dumps(str(path).replace('%', '%%'), ensure_ascii=False)


def native_config(policy, context):
    root = Path(policy['root'])
    if not root.is_dir():
        raise Blocked('Directory does not exist: ' + str(root))
    if any(c in str(root) for c in '*?[]'):
        raise Blocked('Native root contains glob characters; safe deployment is not possible')
    if root.stat().st_uid != os.getuid():
        raise Blocked('Directory is not owned by the current user')
    for item in policy.get('layout', []):
        if not (root / item).exists():
            raise Blocked('Directory layout changed; reconnect the resource: ' + item)
    if '/JetBrains/' in str(root) and ide_running(context):
        raise Blocked('IDE is using the cache; preserve it this round')
    exclusions = set()
    # Protect open objects; if the root itself is in use, preserve the entire root.
    for ref in context['refs']:
        p = Path(ref)
        if p == root:
            raise Blocked('Directory root is in use by an active consumer')
        if p.is_relative_to(root):
            exclusions.add(p)
    patterns = policy.get('patterns', ['*'])
    for p in root.iterdir():
        if not any(fnmatch.fnmatch(p.name, pat) for pat in patterns):
            exclusions.add(p)
    count = 0
    deadline = time.monotonic() + 40
    def scan_error(exc):
        raise Blocked('Protection scan failed; preserve the entire item: ' + str(exc))
    for base, dirs, files in os.walk(root, followlinks=False, onerror=scan_error):
        for name in dirs + files:
            p = Path(base) / name
            count += 1
            if count > 200000 or time.monotonic() > deadline:
                raise Blocked('Protection scan exceeds the budget; narrow the directory scope')
            suffixes = ('.sqlite', '.sqlite3', '.db', '.pem', '.key', '.p12', '.gpg', '.bak')
            database = any(name.endswith(ext + tail) for ext in ('.sqlite', '.sqlite3', '.db')
                           for tail in ('-wal', '-shm', '-journal'))
            if p.is_symlink() or name in PROTECTED or name.startswith('.env.') or name.endswith(suffixes) or database or any(
                fnmatch.fnmatch(str(p.relative_to(root)), pat) or fnmatch.fnmatch(name, pat)
                for pat in policy.get('exclude', [])
            ):
                exclusions.add(p)
        dirs[:] = [name for name in dirs if Path(base) / name not in exclusions]
    days = policy.get('retention_days', 14)
    # e removes contents only, not the registered root; mM explicitly uses file/directory mtime so preview access does not affect TTL.
    text = f'e {quote(root)} - - - mM:{days:g}d -\n'
    for p in sorted(exclusions):
        if any(c in str(p) for c in '*?[]'):
            raise Blocked('Protected path contains glob characters; preserve the entire item to avoid incorrect exclusions')
        text += f'x {quote(p)} - - - - -\n'
    return text, len(exclusions)


def cache_command(action):
    executables = {'uv': ['uv', 'cache', 'clean', '--cache-dir', str(config.HOME / '.cache/uv'), '--no-config', '--offline'],
                   'pip': ['pip', '--cache-dir', str(config.HOME / '.cache/pip'), 'cache', 'purge'],
                   'npm': ['npm', '--cache', str(config.HOME / '.npm'), 'cache', 'clean', '--force']}
    argv = executables[action].copy()
    executable = shutil.which(argv[0])
    if not executable:
        raise Blocked('Official tool is not installed: ' + argv[0])
    argv[0] = executable
    return argv


def system_install_state():
    """True means a trusted installation marker; False means absent; None means insufficient permissions or an untrusted marker."""
    try:
        info = Path('/etc/t-c/installed.json').lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        return None
    return True


def perform(policy, apply=False):
    config.validate_policy(policy)
    started = time.time()
    result = {'id': policy['id'], 'at': started, 'mode': 'apply' if apply else 'preview', 'status': 'failed'}
    before = os.statvfs(config.HOME)
    try:
        kind = policy['kind']
        if kind == 'directory':
            native, protected = native_config(policy, live_references())
            result['protected_paths'] = protected
            result['backend'] = 'systemd-tmpfiles'
            args = ['/usr/bin/systemd-tmpfiles', '--user', '--clean']
            if not apply:
                args.append('--dry-run')
            result.update(command(args + ['-'], input_text=native))
            result['status'] = 'success' if result['returncode'] == 0 else 'failed'
        elif kind in {'claude_sessions', 'claude_outputs'}:
            context = live_references()
            candidates, skipped = collect(policy, context=context)
            result.update(candidate_groups=len(candidates), estimated_allocated_bytes=sum(c.allocated for c in candidates),
                          candidates=[c.label for c in candidates[:80]], candidates_truncated=len(candidates) > 80,
                          protected_count=len(skipped), protected_reasons=skipped[:30], deleted_files=0,
                          unlinked_allocated_bytes=0)
            if apply:
                context = live_references()
                failures = []
                for c in candidates:
                    try:
                        n, blocks = remove_candidate(c, context)
                        result['deleted_files'] += n
                        result['unlinked_allocated_bytes'] += blocks
                    except (Blocked, OSError) as exc:
                        failures.append(str(exc))
                if failures:
                    result['execution_skips'] = failures[:30]
                    result['status'] = 'degraded'
                else:
                    result['status'] = 'success'
            else:
                result['status'] = 'success'
        elif kind == 'package_cache':
            context = live_references()
            if any(comm in {'uv', 'pip', 'pip3', 'npm'} for comm, _ in context['commands']):
                raise Blocked('Package manager is running; avoid racing installation or builds')
            argv = cache_command(policy['action'])
            if apply:
                result.update(command(argv, timeout=180))
            else:
                result.update(returncode=0, output='Will invoke the official cache entry point without scanning or deleting virtual environments: ' + ' '.join(argv))
            result['status'] = 'success' if result['returncode'] == 0 else 'failed'
        elif kind == 'legacy_gc':
            _, timer = LEGACY[policy['action']]
            from .deploy import MARKER, PREVIEW_NAMES, SERVICE_NAMES
            managed = (SERVICE_NAMES if apply else PREVIEW_NAMES)[policy['action']]
            unit = config.HOME / '.config/systemd/user' / managed
            if not unit.is_file() or unit.is_symlink() or not unit.read_text().startswith(MARKER):
                raise Blocked('Restricted domain entry point is not installed: ' + managed + '; wait for the original owner to deliver a canonical quiescent unit, then run mach clean prepare ' + policy['id'])
            if apply:
                enabled = command(['/usr/bin/systemctl', '--user', 'is-enabled', timer])
                if enabled['output'].strip() in {'enabled', 'enabled-runtime'}:
                    raise Blocked('Legacy timer remains enabled; duplicate scheduling refused: ' + timer)
            result.update(command(['/usr/bin/systemctl', '--user', 'start', '--wait', managed], timeout=970))
            result['service'] = managed
            result['status'] = 'success' if result['returncode'] == 0 else 'failed'
        elif kind == 'system':
            installed = system_install_state()
            if installed is None:
                result.update(status='unverified', output='Installation marker is unreadable or untrusted; installation cannot be considered absent. If initial reclamation already ran, authenticate in a real terminal and run mach cleansystem-finish; never repeat initial reclamation.')
            elif installed:
                result.update(status='managed_native', output='Administrator installation marker found; this does not prove reclamation succeeded or the timer is running. Inspect native state with sudo /usr/local/libexec/t-c-system --status.')
            else:
                result.update(status='needs_admin', output='No system-maintenance installation marker found; verify native state first. Run mach cleansystem-install only for initial installation, or mach cleansystem-finish if initial reclamation already ran. No system reclamation occurred in this run.')
            result['action'] = policy['action']
    except (Blocked, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        result.update(status='blocked' if isinstance(exc, Blocked) else 'failed', error=str(exc))
    after = os.statvfs(config.HOME)
    result['disk_available_delta_bytes'] = (after.f_bavail - before.f_bavail) * after.f_frsize
    result['duration_seconds'] = round(time.time() - started, 3)
    return result


def retire(policy, result):
    if policy.get('one_shot') and result.get('mode') == 'apply' and result['status'] == 'success':
        data = config.load(config.CONFIG)
        for p in data['policies']:
            if p['id'] == policy['id']:
                p['enabled'] = False
        config.save(data, config.CONFIG)


def run(policies, apply=False):
    results = []
    with exclusive():
        for policy in policies:
            result = perform(policy, apply)
            if apply:
                record(result)
                retire(policy, result)
            results.append(result)
    return results
