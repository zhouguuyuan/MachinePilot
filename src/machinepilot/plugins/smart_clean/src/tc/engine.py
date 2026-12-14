"""Preview by default with exact roots, activity protection, and per-file identity checks; never recursively rm entire directories."""
import errno
import fnmatch
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from .config import HOME, validate_policy

UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
PROTECTED = {'memory', 'LocalHistory', 'scratch', 'scratches', '.git', '.ssh', '.gnupg',
             '.venv', 'venv', 'secret', 'secrets', 'credentials.json', 'settings.json', 'settings.local.json',
             'CLAUDE.md', '.env', 'auth.json', 'tokens.json', 'Cookies', 'Login Data', 'Web Data',
             'backups', 'backup', 'Archive', 'archive'}
# These authentication/session daemons do not consume registered caches; never read their protected memory or credentials.
INFRA = {'systemd', '(sd-pam)', 'gpg-agent', 'ssh-agent', 'gcr-ssh-agent'}


class Blocked(RuntimeError):
    pass


class Protected(Blocked):
    """Recognized objects intentionally preserved, not scan failures."""


def live_references():
    if os.environ.get('TC_ACTIVITY_SOURCE') == 'systemd':
        from .activity import consume
        return consume()
    return scan_live_references()


def scan_live_references():
    refs, sessions, commands = set(), set(), []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            comm = (proc / 'comm').read_text().strip()
            if comm in INFRA:
                continue
            cmd = (proc / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
            commands.append((comm, cmd))
            paths = []
            try:
                paths.append(os.readlink(proc / 'cwd'))
            except FileNotFoundError:
                pass
            for fd in (proc / 'fd').iterdir():
                try:
                    paths.append(os.readlink(fd).removesuffix(' (deleted)'))
                except FileNotFoundError:
                    pass
            for p in paths:
                if p.startswith('/'):
                    refs.add(p)
                m = re.search(r'/claude-\d+/[^/]+/([0-9a-f-]{36})(?:/|$)', p)
                if m:
                    sessions.add(m[1])
            for m in re.finditer(r'(?:--resume|--session-id)\s+([0-9a-f-]{36})', cmd):
                sessions.add(m[1])
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as exc:
            raise Blocked('Active-consumer information is unreadable; preserve candidates for this policy: ' + str(proc) + ' (' + str(exc) + ')') from exc
    return {'refs': refs, 'sessions': sessions, 'commands': commands}


def ide_running(context):
    return any(comm.lower().startswith('pycharm') or
               (comm == 'java' and ('pycharm' in cmd.lower() or '/jbr/bin/java' in cmd.lower()))
               for comm, cmd in context['commands'])


def stamp(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns)


@dataclass
class Candidate:
    roots: list
    records: list
    allocated: int
    newest: float

    @property
    def label(self):
        return ', '.join(str(p) for p in self.roots)


def tree(paths, *, budget, exclusions=()):
    records, blocks, newest, seen = [], 0, 0, set()
    for root in paths:
        stack = [Path(root)]
        while stack:
            p = stack.pop()
            budget[0] -= 1
            if budget[0] < 0 or time.monotonic() > budget[1]:
                raise Blocked('Scan budget exhausted for this batch; nothing deleted. Narrow the directory scope')
            s = p.lstat()
            if stat.S_ISLNK(s.st_mode) or p.resolve() != p:
                raise Protected('Object or ancestor is a symlink; preserve: ' + str(p))
            if s.st_uid != os.getuid():
                raise Blocked('File is not owned by the current user; preserve: ' + str(p))
            if p.name in PROTECTED or any(fnmatch.fnmatch(str(p), pat) or fnmatch.fnmatch(p.name, pat) for pat in exclusions):
                raise Protected('Matched protection or exclusion: ' + str(p))
            if not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)):
                raise Blocked('Special file; preserve: ' + str(p))
            records.append((p, stamp(s)))
            newest = max(newest, s.st_mtime)
            if (s.st_dev, s.st_ino) not in seen:
                blocks += s.st_blocks * 512
                seen.add((s.st_dev, s.st_ino))
            if stat.S_ISDIR(s.st_mode):
                with os.scandir(p) as entries:
                    stack.extend(Path(e.path) for e in entries)
    return Candidate(list(paths), records, blocks, newest)


def referenced(c, context):
    if any((root.stem if root.suffix == '.jsonl' else root.name) in context['sessions'] for root in c.roots):
        return True
    return any(ref == str(root) or ref.startswith(str(root) + '/')
               for root in c.roots for ref in context['refs'])


def collect(policy, *, context=None, now=None):
    validate_policy(policy)
    root = Path(policy['root'])
    if not root.is_dir():
        raise Blocked('Directory is missing or unreadable: ' + str(root))
    context = context if context is not None else live_references()
    context = dict(context, sessions=set(context['sessions']) | set(policy.get('pinned_sessions', [])))
    now = time.time() if now is None else now
    cutoff = now - policy.get('retention_days', 14) * 86400
    budget = [200000, time.monotonic() + 100]
    groups = []
    skipped = []
    kind = policy['kind']
    if kind == 'claude_sessions':
        for project in root.iterdir():
            if not project.is_dir() or project.is_symlink() or not project.name.startswith('-'):
                continue
            project_groups = []
            ids = {p.stem for p in project.iterdir() if p.suffix == '.jsonl' and UUID.fullmatch(p.stem)}
            for sid in ids:
                paths = [project / (sid + '.jsonl')]
                directory = project / sid
                if directory.exists():
                    paths.append(directory)
                try:
                    c = tree(paths, budget=budget, exclusions=policy.get('exclude', []))
                    project_groups.append((sid, c))
                except Protected as exc:
                    skipped.append(str(exc))
                except (OSError, Blocked) as exc:
                    raise Blocked('Session scan incomplete; preserve the entire item: ' + str(exc)) from exc
            project_groups.sort(key=lambda pair: pair[1].newest, reverse=True)
            for index, (sid, c) in enumerate(project_groups):
                if index < policy.get('min_keep', 3) or sid in context['sessions']:
                    skipped.append('Preserve recent or active session: ' + sid)
                else:
                    groups.append(c)
    elif kind == 'claude_outputs':
        native = root / ('claude-' + str(os.getuid()))
        if native.exists():
            for project in native.iterdir():
                if not project.is_dir() or project.is_symlink() or not project.name.startswith('-'):
                    continue
                for session in project.iterdir():
                    if not UUID.fullmatch(session.name) or session.name in context['sessions'] or session.is_symlink():
                        continue
                    tasks = session / 'tasks'
                    if not tasks.is_dir() or tasks.is_symlink():
                        continue
                    for p in tasks.iterdir():
                        if p.suffix == '.output':
                            try:
                                groups.append(tree([p], budget=budget, exclusions=policy.get('exclude', [])))
                            except Protected as exc:
                                skipped.append(str(exc))
                            except (OSError, Blocked) as exc:
                                raise Blocked('Output scan incomplete; preserve the entire item: ' + str(exc)) from exc
        for p in root.iterdir():
            if re.fullmatch(r'uutils_sort[A-Za-z0-9]+', p.name):
                try:
                    groups.append(tree([p], budget=budget))
                except Protected as exc:
                    skipped.append(str(exc))
                except (OSError, Blocked) as exc:
                    raise Blocked('Session scan incomplete; preserve the entire item: ' + str(exc)) from exc
    else:
        raise ValueError('This adapter is not a directory policy')
    eligible = []
    for c in groups:
        if c.newest >= cutoff:
            continue
        if referenced(c, context):
            skipped.append('Active reference: ' + c.label)
        else:
            eligible.append(c)
    return eligible, skipped


def open_parent(path):
    """Use openat one level at a time without following any ancestor symlinks."""
    parts = path.absolute().parts
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in parts[1:-1]:
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def remove_candidate(c, context):
    if referenced(c, context):
        raise Blocked('Active reference detected before execution: ' + c.label)
    # Validate the whole group first, then delete only previewed regular files; never recursively remove content added later.
    for path, expected in c.records:
        if stamp(path.lstat()) != expected or path.resolve() != path:
            raise Blocked('File identity or content changed before execution: ' + str(path))
    deleted, allocated = 0, 0
    for path, expected in sorted(c.records, key=lambda row: len(row[0].parts), reverse=True):
        fd = open_parent(path)
        try:
            s = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if (s.st_dev, s.st_ino) != expected[:2]:
                raise Blocked('Object was replaced during deletion: ' + str(path))
            if stat.S_ISDIR(s.st_mode):
                try:
                    os.rmdir(path.name, dir_fd=fd)
                except OSError as exc:
                    if exc.errno != errno.ENOTEMPTY:
                        raise
            else:
                if stamp(s) != expected:
                    raise Blocked('File changed during deletion: ' + str(path))
                os.unlink(path.name, dir_fd=fd)
                allocated += s.st_blocks * 512 if s.st_nlink == 1 else 0
                deleted += 1
        finally:
            os.close(fd)
    return deleted, allocated
